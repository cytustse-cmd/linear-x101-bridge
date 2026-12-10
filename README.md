# linear-x101-bridge

Add the `x101` label to a Linear issue. Every ~5 minutes GitHub Actions wakes InstaBox x101,
starts a Capy thread on it, and posts the result back to the issue as a comment (prefixed "🤖 x101").
New comments on the issue are forwarded to the same Capy thread. Mark the issue Done to stop.

Repo secrets: LINEAR_API_KEY, CAPY_API_KEY, INSTABOX_API_KEY.
