"""Manual UI operations and their API equivalents, audited against Flask's routes.

Navigation, picker state and table layout are representations of the listed data
operations. None is an exception permitting a new state-changing UI-only action.
"""

JOB = '0123456789abcdef01234567'

#: The deliberate exceptions, with their reasons: a token that could be issued over the API
#: would be issued with whatever token leaked, which is what it exists to stop (#345), and
#: an API caller already holds the token the settings page fetches for its owner.
UI_ONLY_OPERATIONS = {
    'authentication.issue_management_token': 'only a signed-in admin may issue the management token',
    'authentication.revoke_management_token': 'pairs with the issue; the token is gone with the admin role',
    'admin.show_apitoken': 'an API caller sends its own token with every request, so there is nothing to fetch',
    # #349: the directory shows account names (roles only to an admin); the API has no
    # listing of accounts below the management token's admin/users. A token holder reads a
    # name's submissions with GET jobs?username=, which profile_of maps to
    'explore.users': 'a directory of account names, which the API does not list below admin/users',
}
UI_OPERATIONS = {
    'authentication.register': [('POST', 'auth/register')],
    'authentication.login': [('POST', 'auth/token')],
    'authentication.logout': [('DELETE', 'auth/token')],
    'authentication.settings': [('GET', 'me'), ('GET', 'me/filters'), ('GET', 'me/columns')],
    'authentication.delete_account': [('DELETE', 'me')],
    # #347/#349: the account, its jobs and submissions by username; a peer's page only the submissions
    'authentication.profile': [('GET', 'me'), ('GET', 'jobs'), ('GET', 'jobs/count')],
    'authentication.profile_of': [('GET', 'jobs'), ('GET', 'jobs/count')],
    'admin.change_username': [('PUT', 'me/username')],
    'admin.change_password': [('PUT', 'me/password')],
    'admin.change_default_filter': [('PUT', 'me/filters')],
    'admin.change_theme': [('PUT', 'me/theme')],
    'admin.change_column_settings': [('PUT', 'me/columns')],
    'admin.reset_column_settings': [('DELETE', 'me/columns')],
    'admin.regenerate_apitoken': [('POST', 'me/apitoken')],
    'admin.regenerate_legacy_apitokens': [('POST', 'admin/users/regenerate_legacy_apitokens')],
    'admin.users': [('GET', 'admin/users')],
    'admin.change_user_role': [('PUT', 'admin/users/2/role')],
    'admin.delete_user': [('DELETE', 'admin/users/2')],
    'admin.server': [('GET', 'admin/server')],
    'admin.change_server': [('PUT', 'admin/server')],
    'admin.reset_server': [('POST', 'respawn')],
    'admin.schedule_rebuild_index': [('POST', 'rebuild_index')],
    'admin.schedule_recalc_pichashes': [('POST', 'recalculate_pichashes')],
    'admin.schedule_recalc_minhashes': [('POST', 'recalculate_minhashes')],
    'admin.schedule_repair_minhashes': [('POST', 'repair_minhashes')],
    'admin.schedule_recompute_family_stats': [('POST', 'recompute_family_stats')],
    'admin.schedule_rebuild_picblockhash_index': [('POST', 'rebuild_picblockhash_index')],
    'explore.modifyFamily': [('PUT', 'families/1'), ('DELETE', 'families/1')],
    'explore.family_names': [('GET', 'search/families')],
    'explore.families': [('GET', 'search/families')],
    'explore.modifySample': [('PUT', 'samples/1'), ('DELETE', 'samples/1')],
    'explore.samples': [('GET', 'search/samples')],
    'explore.functions': [('GET', 'search/functions')],
    'explore.family_by_id': [('GET', 'families/1')],
    'explore.sample_by_id': [('GET', 'samples/1'), ('GET', 'search/functions')],
    'explore.modifyFunction': [('PUT', 'functions/1')],
    'explore.function_by_id': [('GET', 'functions/1')],
    'explore.suggested_names': [('GET', 'samples/1/label_suggestions'), ('PUT', 'functions/1')],
    'explore.fetchDotGraph': [('GET', 'functions/1/graph')],
    'explore.fetchCombinedDotGraph': [('GET', 'functions/1/diff/2')],
    'explore.findLoops': [('POST', 'graphs/loops')],
    'explore.getPicBlockMatches': [('GET', 'query/picblockhash/0123456789abcdef/summary')],
    'explore.statistics': [('GET', 'status'), ('GET', 'jobs/stats')],
    'explore.search': [('GET', 'search/families'), ('GET', 'search/samples'), ('GET', 'search/functions')],
    'analyze.blocks_family': [('GET', 'uniqueblocks/family/1')],
    'analyze.blocks_sample': [('GET', 'uniqueblocks/samples/1')],
    'analyze.unique_blocks': [('GET', 'search/samples'), ('GET', 'uniqueblocks/samples/1')],
    'analyze.start_unique_blocks': [('GET', 'uniqueblocks/samples/1')],
    'analyze.compare_submit_query': [('POST', 'query')],
    'analyze.cross_compare_from_hash_list': [('POST', 'selections/samples/by-sha256')],
    'analyze.cross_compare': [('GET', 'search/samples'), ('GET', 'matches/sample/cross/1,2')],
    'analyze.start_cross_compare': [('GET', 'matches/sample/cross/1,2')],
    'analyze.compare': [('GET', 'search/samples'), ('GET', 'matches/sample/1')],
    'analyze.compare_versus': [('GET', 'search/samples'), ('GET', 'matches/sample/1/2')],
    'analyze.compare_all': [('GET', 'matches/sample/1')],
    'analyze.compare_function': [('POST', 'functions/1/analyze')],
    'analyze.compare_vs': [('GET', 'matches/sample/1/2')],
    'analyze.query': [('POST', 'query'), ('POST', 'query/binary'), ('POST', 'query/binary/mapped/4194304')],
    'data.diagram_file': [('GET', f'jobs/{JOB}/diagram')],
    'data.import_view': [('POST', 'import')],
    'data.import_complete': [('POST', 'import')],
    'data.export_view': [('GET', 'export'), ('GET', 'export/1,2')],
    'data.specific_export': [('GET', 'exports/family/1'), ('GET', 'exports/sample/1')],
    'data.match_functions': [('GET', 'matches/function/1/2'), ('GET', 'functions/1/diff/2')],
    'data.match_functions_diff': [('GET', 'functions/1/diff/2')],
    'data.download_result': [('GET', f'jobs/{JOB}/download')],
    'data.result': [('GET', f'jobs/{JOB}/result'), ('GET', f'jobs/{JOB}/filtered'), ('GET', f'jobs/{JOB}/cross'), ('GET', f'jobs/{JOB}/yara')],
    'data.linkhunt': [('GET', f'jobs/{JOB}/linkhunt')],
    'data.jobs': [('GET', 'jobs'), ('GET', 'jobs/count')],
    # #349: the tabs hold the query, submit and import forms, which post to their own routes
    'data.ingest': [('POST', 'query'), ('POST', 'query/binary')],
    'data.job_by_id': [('GET', f'jobs/{JOB}')],
    'data.rerun_job_by_id': [('POST', f'jobs/{JOB}/rerun')],
    'data.job_status': [('GET', f'jobs/{JOB}/status')],
    'data.delete_job_by_id': [('DELETE', f'jobs/{JOB}'), ('POST', 'jobs/delete-selection')],
    'data.request_filename_info': [('POST', 'uploads/metadata')],
    'data.submit_or_query': [('POST', 'samples'), ('POST', 'samples/binary'), ('POST', 'query')],
    'data.submit': [('POST', 'samples'), ('POST', 'samples/binary')],
    'data.promote_query': [('POST', f'jobs/{JOB}/promote')],
}
PUBLIC_API_OPERATIONS = {('POST', 'auth/register'), ('POST', 'auth/token')}
