-- Run after 005_patient_snapshot_v3.sql. Synthetic rows are rolled back.
begin;
do $$
declare
    w uuid := gen_random_uuid();
    u uuid := gen_random_uuid();
    d uuid := gen_random_uuid();
    e uuid := gen_random_uuid();
    req jsonb;
    response jsonb;
    denied boolean;
begin
    insert into icu_sync.workspaces(id) values (w);
    insert into icu_sync.members(workspace_id, user_id) values (w, u);
    insert into icu_sync.devices(workspace_id, user_id, device_id, label)
        values (w, u, d, 'Synthetic v3 test');
    perform set_config('request.jwt.claim.sub', u::text, true);

    req := jsonb_build_object(
        'workspace_id', w, 'device_id', d, 'operations', jsonb_build_array(
            jsonb_build_object(
                'operation_id', gen_random_uuid(), 'entity_type', 'patient_snapshot_v1',
                'entity_id', e, 'operation', 'upsert', 'base_server_version', 0,
                'payload', jsonb_build_object(
                    'schema_version', 3, 'patient', jsonb_build_object(
                        'type', 'Patient', 'fields', jsonb_build_object(
                            'id', jsonb_build_object('type', 'UUID', 'value', e::text),
                            'care_mode', jsonb_build_object('type', 'CareMode', 'value', 'er'),
                            '_round_reviews', jsonb_build_object('type', 'tuple', 'value', '[]'::jsonb)
                        )
                    )
                )
            )
        )
    );
    response := public.icu_sync_push(req);
    assert response#>>'{results,0,status}' = 'accepted', 'V3 patient push failed';
    assert public.icu_sync_push(req) = response, 'V3 retry is not idempotent';
    assert public.icu_sync_pull(w, d, 0, 100)#>>'{changes,0,payload,schema_version}' = '3',
        'V3 payload was not preserved';

    req := jsonb_set(req, '{operations,0,operation_id}', to_jsonb(gen_random_uuid()));
    req := jsonb_set(req, '{operations,0,entity_id}', to_jsonb(gen_random_uuid()));
    req := jsonb_set(req, '{operations,0,payload,patient,fields,id,value}',
        req#>'{operations,0,entity_id}');
    req := jsonb_set(req, '{operations,0,payload,schema_version}', '2'::jsonb);
    response := public.icu_sync_push(req);
    assert response#>>'{results,0,status}' = 'accepted', 'V2 compatibility failed';

    req := jsonb_set(req, '{operations,0,operation_id}', to_jsonb(gen_random_uuid()));
    req := jsonb_set(req, '{operations,0,entity_id}', to_jsonb(gen_random_uuid()));
    req := jsonb_set(req, '{operations,0,payload,patient,fields,id,value}',
        req#>'{operations,0,entity_id}');
    req := jsonb_set(req, '{operations,0,payload,schema_version}', '1'::jsonb);
    response := public.icu_sync_push(req);
    assert response#>>'{results,0,status}' = 'accepted', 'V1 compatibility failed';

    req := jsonb_set(req, '{operations,0,operation_id}', to_jsonb(gen_random_uuid()));
    req := jsonb_set(req, '{operations,0,payload,schema_version}', '4'::jsonb);
    denied := false;
    begin
        perform public.icu_sync_push(req);
    exception when invalid_parameter_value then denied := true;
    end;
    assert denied, 'Unknown snapshot version was accepted';
end;
$$;
select 'PASS: v3 push and retry, v1/v2 compatibility, unknown version rejected' as verification;
rollback;
