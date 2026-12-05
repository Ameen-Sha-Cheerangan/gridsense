# Integration tests

Owned by the Platform squad, with scenarios contributed by everyone. These run against the full Compose stack.

Scenarios the system must pass:
1. Raw data is loaded, cleaned and appears in the Forecast Explorer.
2. An inspection outcome entered in the Anomaly Inbox becomes a stored label.
3. A knowledge question returns a cited answer. An out-of-scope question is refused.
4. A complaint is triaged, approved by a named user, and a ticket exists with an audit record.
5. With one service stopped, the console and the agent show degraded behaviour instead of failing.

Also here: contract tests that check each service against its file in `contracts/api/`.
