# GitHub Coordination

## Running shared-claim workflow

The kit runs the workflow described in [workflow.json](proposed/workflow.json). Shared claims let only one worker own a pull request or issue at a time, and a waiting claim does not hold a worker thread.

`workflow.ownership_verification.wait_seconds` must be finite, nonnegative, and no greater than Python's `threading.TIMEOUT_MAX`. Manifest loading rejects longer waits because batch startup sleeps for this duration.
