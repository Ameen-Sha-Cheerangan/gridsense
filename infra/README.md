# infra

Owned by the Platform squad. Put here: the Docker Compose file that starts every service and the database, the gateway configuration, helper scripts for CI, and the deployment steps.

Nothing is provided. Required: one command starts the whole system; health checks decide readiness; secrets come from `.env`; images are tagged with the commit.
Reference: Sections 9.2, 9.3 and Appendix A of the brief.
