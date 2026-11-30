-- Run against a disposable/local database or inside this rollback-only transaction.
begin;
do $$
declare
    u1 uuid := gen_random_uuid();
    u2 uuid := gen_random_uuid();
    w1 uuid;
    w2 uuid;
    d uuid;
    result jsonb;
    n integer;
begin
    perform set_config('request.jwt.claim.sub', u1::text, true);
    d := gen_random_uuid();
    result := public.icu_sync_bootstrap(d, 'Account one laptop');
    w1 := (result->>'workspace_id')::uuid;
    if result->>'user_id' <> u1::text or result->>'device_status' <> 'active' then
        raise exception 'First account bootstrap failed';
    end if;
    if (public.icu_sync_bootstrap(d, 'Renamed device')->>'workspace_id')::uuid <> w1 then
        raise exception 'Bootstrap was not idempotent';
    end if;

    for n in 2..10 loop
        perform public.icu_sync_bootstrap(gen_random_uuid(), 'Device ' || n);
    end loop;
    begin
        perform public.icu_sync_bootstrap(gen_random_uuid(), 'Device 11');
        raise exception 'Eleventh active device was accepted';
    exception when program_limit_exceeded then null;
    end;

    perform set_config('request.jwt.claim.sub', u2::text, true);
    result := public.icu_sync_bootstrap(gen_random_uuid(), 'Account two laptop');
    w2 := (result->>'workspace_id')::uuid;
    if w1 = w2 then raise exception 'Accounts shared a workspace'; end if;
    begin
        perform public.icu_sync_list_devices(w1);
        raise exception 'Cross-account device listing was accepted';
    exception when insufficient_privilege then null;
    end;

    perform set_config('request.jwt.claim.sub', u1::text, true);
    perform public.icu_sync_revoke_device(w1, d);
    if public.icu_sync_bootstrap(d, 'Revoked device')->>'device_status' <> 'revoked' then
        raise exception 'Revoked device silently reactivated';
    end if;
end;
$$;
rollback;
