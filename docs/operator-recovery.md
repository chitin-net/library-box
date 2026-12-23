# Operator recovery — three layers

Library Box is offline: there is no email to send a "forgot password" link
to. Recovery is layered so that a lost credential never means a locked box,
but the layers get progressively more privileged.

## 1. Recovery code (self-service, any user)

Every enrolled account — operator or not — gets a one-time recovery code
shown exactly once at enroll/provision time. `POST /api/auth/recover` with
`username`, `recovery_code`, and a `new_password` resets that account's
password and invalidates its sessions. This is the normal path: write the
code down (or hand it to the clinic's records custodian) when the account is
created.

If the code is lost too, that single account needs help from a higher layer.

## 2. Operator-assisted reset (any user, operator required)

An operator can reset any other user's password via
`POST /api/auth/operator-reset` (requires an operator session). This covers
"a patient/visitor forgot their password and recovery code" without needing
console access — as long as at least one operator can still log in.

## 3. Physical console (last resort, lost operator credentials)

If the *operator* account itself loses both password and recovery code, the
box would otherwise be permanently locked (self-enrollment cannot mint a new
operator once one exists, and no other account can promote itself). The
console is the deliberate way out:

```
python -m librarybox.identity reset-operator --db <jobs-db-path> \
    --username <operator-username> [--new-password PW | --gen-password]
```

This resets the named operator's password directly against the sqlite file,
invalidates their sessions, and prints a fresh one-time recovery code. It
refuses (nonzero exit) if the target account is not an operator.

This requires shell access on the box itself — that is the intended
physical-security boundary. Whoever can get a terminal on the device already
has root, so gating operator recovery on physical presence does not create a
new attack surface; it just formalizes the one that already exists.

The same CLI provisions the first operator at deployment time:

```
python -m librarybox.identity provision-operator --db <jobs-db-path> \
    --username <operator-username> [--password PW | --gen-password]
```

## Deployment mode: `LIBRARYBOX_OPERATOR_MODE`

By default (`first_user`, the PoC default) the first self-enrolled account
becomes the operator — fine for a single trusted deployer, wrong for a
public clinic portal where the first stranger to enroll would become
operator.

Set `LIBRARYBOX_OPERATOR_MODE=provisioned` for a clinic deployment. In this
mode self-enrollment never grants operator status; run
`provision-operator` once during setup (before or after opening enrollment —
order doesn't matter) to create the operator account explicitly.
