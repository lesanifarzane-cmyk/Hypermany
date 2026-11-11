# Please provide container termination details for two crashed deployments

Two deployments of our scanner and dashboard reached their initial healthcheck, ran for hours, and are now reported as crashed and stopped. No healthy instance is listed in the active deployments for either service. We want to understand why the containers terminated before deciding on recovery, and whether the incidents have a common cause. Please do not restart, redeploy, change resources, or modify our project as part of this diagnostic request.

## Resources and timing

- Project: `Zaramonad1`, project ID `1721e1bc-dd41-4058-a1f8-75da9248e174`
- Production environment ID: `7f21636c-9bcc-4830-85d8-aa6747b43fce`
- Production service ID: `75094eb7-5a77-4e8d-9d6c-69bd345b07b3`
- Production deployment ID: `06f69f90-207a-4386-8224-27b5b72a67b2`; instance ID: `7ccacec3-b89a-4f30-94a6-cfc7199e271a`; commit `6b31e607921a50673d77c3bc3dd6f0d86737a514`; status updated to CRASHED at `2026-11-10T16:23:58.601Z`.
- Sandbox environment ID: `d82aac68-a885-45ac-aa78-63eb7fc7c781`
- Sandbox service ID: `dea345cd-1bc5-47df-861c-a0839f28b701`
- Sandbox deployment ID: `b31e7821-2077-4f1f-b59e-db84d777f88e`; instance ID: `0ff50163-c3f7-45e9-b873-f04fb15c1b29`; commit `c69d6216a8eec66563261e96e99308a7a54285e7`; status updated to CRASHED at `2026-11-10T04:12:47.454Z`.

## Evidence and request

The Railway GraphQL deployment events show the original healthcheck step completed for production at `2026-11-09T23:20:43.656Z` and for sandbox at `2026-11-09T23:14:58.305Z`. The recovered logs contain 11 application startup messages for each deployment. The latest startup messages were `2026-11-10T15:41:12.062450038Z` for production and `2026-11-10T04:06:30.002063431Z` for sandbox; the configured restart policy reports ON_FAILURE with a maximum of 10 retries. This does not establish the reason for each termination. The last application log timestamps observed were `2026-11-10T16:23:35.349964684Z` for production and `2026-11-10T04:12:45.325269308Z` for sandbox; neither identified the termination reason. The deployment diagnosis field returned null. Minute-sampled memory usage was below the reported approximately 1 GB limit, but that does not rule out a brief spike or OOM. No application restart, configuration change, deployment, or database operation was performed during this investigation.

Please provide, if retained, the container/process exit codes, terminating signals, OOM-kill and resource-limit events, runtime/container and platform events, restart attempts, subsequent healthcheck failures, and any host/platform interruption evidence for these two instances, particularly at the timestamps above. Please indicate which details are unavailable or expired and whether the two terminations share a platform-level reason.

The user requested a support-ready path if the available API does not expose termination details; the assistant recommended contacting Railway because the observed diagnosis and logs do not establish a root cause. This is a request for diagnostic information, not authorization to alter any resource.

Prepared with Railway's support template (v1).
