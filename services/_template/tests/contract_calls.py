"""Calls used by tests/test_contract.py once contracts/api/<service>.yaml exists for this service.

Add one call per operation with a JSON success body: CALLS[("get", "/api/v1/...")] = function(request) -> response
(a list of functions when one operation has several kinds of body). Add a few failures to ERRORS as
"name": (status, function); their bodies must be the error envelope {code, message, request_id}.
PUBLIC lists /api/ paths that need no token. See services/forecast/tests/contract_calls.py for a full example.
"""
PUBLIC: set[str] = set()
CALLS: dict = {}
ERRORS: dict = {}
