# Deployment secrets

One SOPS-encrypted file per environment: `<env>.sops.yaml` (DEPLOYMENT.md 6.3), encrypted with age.
Nothing else belongs here; `tests/deploy/test_secrets.py` (T-D-13) fails on any plaintext file.

```bash
sops --encrypt --age <recipients> --in-place deploy/secrets/staging.sops.yaml
```
