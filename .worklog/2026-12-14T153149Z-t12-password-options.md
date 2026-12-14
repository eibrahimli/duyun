# T12: detector for passwords given as command options (fix A)

## Their words

Go ahead with A skip B

## What I did

- **Tests first.** I wrote failing tests: 18 commands with a fake password in option form, plus 19 commands that hold none (`mysql -p` alone, `-P 3306`, `ssh -p 22`, `$VARS`, `<password>`, `docker run -u 1000:1000`, `mkdir -p`, `--pass-through`, `--password-stdin`, prose). The 18 failed; the 19 were already clean.
- **The detector**, in `secrets.py`, runs before the keyword detector. It flags:
  - mysql/mariadb `-pVALUE` (attached only);
  - `sshpass -p`, `redis-cli -a`, mongo tools `-p` and `docker login -p`;
  - `-u`/`--user user:PW` for curl, wget and other HTTP clients;
  - `--password`, `--pass`, `--passwd` and `--*-password` for any program.
  Variables, substitutions and placeholders are skipped. The reason it reports is "password option", never the value.
- **Speed.** I found the first version quadratic: one long line full of `curl` or `mysql` took 18–27 s. I bounded the scan to 300 characters after the program name, which brought it to 0.1 s, and added a speed test.
- **Re-test.** All 7 commands from the earlier test are now refused, and none is saved in any field. All 710 tests pass on 3.9.6 and 3.14.5.
- **README.** I added a line listing the detectors. Fix B (more `.env` names, deeper folders) was skipped, as they asked.

## Files changed

- `solution/lib/nsit/secrets.py`
- `tests/test_secrets.py`
- `README.md`
- `.worklog/2026-12-14T153149Z-t12-password-options.md`

## Where it stands

Done and pushed to PR #14. Waiting for them to merge. A known trade-off: `mongosh -p shop` or `some-tool --password shop` (where `-p` or `--password` prompts and `shop` is the next argument) is refused as a secret. That only stops a rule being saved with that text.
