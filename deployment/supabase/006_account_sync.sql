-- Account-owned workspaces with automatic, auditable device enrollment.
-- Apply after 005_patient_snapshot_v3.sql. Existing push/pull RPCs remain compatible.
begin;

alter table icu_sync.devices
    add column if not exists created_at timestamptz not null default now(),
    add column if not exists last_seen_at timestamptz not null default now();

create unique index if not exists uq_icu_sync_members_one_workspace_per_user
    on icu_sync.members(user_id);

-- Covers the existing membership foreign key and account-scoped device lookups.
create index if not exists ix_icu_sync_devices_workspace_user
    on icu_sync.devices(workspace_id, user_id);

create or replace function icu_sync.require_device(p_workspace uuid, p_device uuid)
returns uuid language plpgsql security definer set search_path = '' as $$
declare v_user uuid := auth.uid();
begin
    if v_user is null then
        raise insufficient_privilege using message = 'Tracker sign-in is required.';
    end if;
    update icu_sync.devices d
       set last_seen_at = now()
      from icu_sync.members m
     where d.workspace_id = p_workspace
       and d.device_id = p_device
       and d.user_id = v_user
       and d.revoked_at is null
       and m.workspace_id = d.workspace_id
       and m.user_id = d.user_id;
    if not found then
        raise insufficient_privilege using message = 'Tracker device is not authorized.';
    end if;
    return v_user;
end;
$$;
revoke all on function icu_sync.require_device(uuid, uuid) from public, anon, authenticated;

create or replace function public.icu_sync_bootstrap(p_device_id uuid, p_label text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    v_user uuid := auth.uid();
    v_workspace uuid;
    v_device icu_sync.devices%rowtype;
begin
    if v_user is null then
        raise insufficient_privilege using message = 'Tracker sign-in is required.';
    end if;
    if p_device_id is null or p_label is null or length(btrim(p_label)) not between 1 and 100
       or p_label ~ E'[\\n\\r]' then
        raise invalid_parameter_value using message = 'Invalid device registration.';
    end if;

    -- Serialize first-use bootstrap for one account without exposing auth.users.
    perform pg_advisory_xact_lock(hashtextextended(v_user::text, 9042026));
    select workspace_id into v_workspace
      from icu_sync.members where user_id = v_user;
    if v_workspace is null then
        v_workspace := gen_random_uuid();
        insert into icu_sync.workspaces(id) values (v_workspace);
        insert into icu_sync.members(workspace_id, user_id) values (v_workspace, v_user);
    end if;

    select * into v_device from icu_sync.devices
     where workspace_id = v_workspace and device_id = p_device_id;
    if found then
        if v_device.user_id <> v_user then
            raise insufficient_privilege using message = 'Tracker device belongs to another account.';
        end if;
        if v_device.revoked_at is null then
            update icu_sync.devices
               set label = btrim(p_label), last_seen_at = now()
             where workspace_id = v_workspace and device_id = p_device_id;
        end if;
    else
        if (select count(*) from icu_sync.devices
             where workspace_id = v_workspace and revoked_at is null) >= 10 then
            raise program_limit_exceeded using message =
                'This account already has 10 active devices. Revoke one before adding another.';
        end if;
        insert into icu_sync.devices(workspace_id, user_id, device_id, label)
        values (v_workspace, v_user, p_device_id, btrim(p_label));
    end if;

    return jsonb_build_object(
        'user_id', v_user,
        'workspace_id', v_workspace,
        'device_id', p_device_id,
        'device_status', case when v_device.revoked_at is null then 'active' else 'revoked' end
    );
end;
$$;

create or replace function public.icu_sync_list_devices(p_workspace_id uuid)
returns jsonb language plpgsql security definer set search_path = '' stable as $$
declare v_user uuid := auth.uid();
begin
    if v_user is null or not exists (
        select 1 from icu_sync.members
         where workspace_id = p_workspace_id and user_id = v_user
    ) then
        raise insufficient_privilege using message = 'Tracker workspace is not authorized.';
    end if;
    return jsonb_build_object(
        'devices', coalesce((
            select jsonb_agg(jsonb_build_object(
                'device_id', d.device_id,
                'label', d.label,
                'created_at', d.created_at,
                'last_seen_at', d.last_seen_at,
                'revoked_at', d.revoked_at
            ) order by d.created_at, d.device_id)
            from icu_sync.devices d where d.workspace_id = p_workspace_id
        ), '[]'::jsonb)
    );
end;
$$;

create or replace function public.icu_sync_revoke_device(
    p_workspace_id uuid, p_device_id uuid
)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare v_user uuid := auth.uid();
begin
    if v_user is null or not exists (
        select 1 from icu_sync.members
         where workspace_id = p_workspace_id and user_id = v_user
    ) then
        raise insufficient_privilege using message = 'Tracker workspace is not authorized.';
    end if;
    update icu_sync.devices
       set revoked_at = coalesce(revoked_at, now())
     where workspace_id = p_workspace_id
       and device_id = p_device_id
       and user_id = v_user;
    if not found then
        raise no_data_found using message = 'Tracker device was not found.';
    end if;
    return jsonb_build_object('revoked', true, 'device_id', p_device_id);
end;
$$;

revoke all on function public.icu_sync_bootstrap(uuid, text) from public, anon, authenticated;
revoke all on function public.icu_sync_list_devices(uuid) from public, anon, authenticated;
revoke all on function public.icu_sync_revoke_device(uuid, uuid) from public, anon, authenticated;
grant execute on function public.icu_sync_bootstrap(uuid, text) to authenticated;
grant execute on function public.icu_sync_list_devices(uuid) to authenticated;
grant execute on function public.icu_sync_revoke_device(uuid, uuid) to authenticated;

comment on function public.icu_sync_bootstrap(uuid, text) is
    'Creates an invited account workspace if needed and enrolls up to ten active devices.';
notify pgrst, 'reload schema';
commit;
