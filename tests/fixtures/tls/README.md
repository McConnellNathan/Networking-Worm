# Disposable TLS test fixtures

These are public, test-only Ed25519 credentials for the loopback integration
suite. The private keys are intentionally checked in and confer no production
authority. Never use this CA or these identities for an experiment deployment.

The CA signs node identities `a`, `b`, and `c`, with matching DNS and
`urn:node:<id>` URI subject alternative names. Certificates are valid from
November 2024 through November 2049. The CA private key is not needed by tests
and is not included. Tests load only these files, not machine/user credentials.

Production certificates and per-run CA provisioning belong to the separate
trusted controller. These fixtures do not implement that controller or prove
network/runtime isolation.
