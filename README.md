# mas-harness-model-plane

The model plane (repository R06, harness H2 Model & Inference). This tree is the health-only shell of
PLANE-BOOTSTRAP-R06 and a first, provisional model service (`src/planeon_model/service/`, see `docs/running.md`): exact CPython 3.12.14, standard library only, one health module
(`src/planeon_model/health/`) with its unittest (`tests/health/`), and the offline packet transport under `ci/`.

## Scope

- Model service: starts the pinned engine as its child, answers one chat call, stops. Without a certificate it
  listens on this machine only. It ran twice with the real model on rented Linux machines; that is no
  proof for a release (`docs/running.md`).
- Health shell: `health()` returns `{"status": "ok", "plane": "model"}`; the WSGI callable `application` answers
  `GET /health` with that mapping as JSON, any other path with 404 and any other method on `/health` with 405.
- No image, database, deployment, hosted workflow, Makefile, porting ledger, third-party dependency.

## Verification

Every pull request is verified by the owner-operated verifier: it runs the packet's offline acceptance commands, here
`python3 -I -B -m unittest discover -s` with `tests/health`, `tests/adoption` and `tests/service`, through
`./ci/verify-offline.sh`, with the hash-pinned task packet and all outbound network denied. The tests in
`tests/service_ports` open ports, so it does not run them.

## What comes next

- `MODEL-001` stays this repository's registered bootstrap: it alone owns the `Makefile`, `ci/run_make_target.py` and
  `PORTING.yaml`, and turns this shell's files from added to modified when it is implemented.
- A native Linux baseline PASS (`CONF-LINUX-001`) is required before a release, not before code is written or merged.
- `LANG-HOTPATH-DECISION-001`, once named here as a second gate, is decided (harness-onion, ADR 0012): it is about four
  services of other repositories and none of this one.

## License

Apache License 2.0; see `LICENSE`.
