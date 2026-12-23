# Optional installed-service checks

These suites were moved out of installed service packages. Run them from the
workspace root with `.venv/bin/python -m unittest checks.test_installed_services -v`.
The runner copies filtered source and these fixtures into a temporary directory,
then starts a separate Python process so service-local `app` imports cannot clash.
Personal databases, uploads, dotenv files and secrets are excluded.

Missing services are skipped. Dodolingo additionally requires `pytest`, available
through `.venv/bin/python -m pip install -r checks/requirements.txt`; the runner
does not install dependencies automatically. Its HTTP
integration test needs loopback binding permission. The independent Dodolingo
source checkout and its upstream tests are unchanged.

Keep fixture layout relative to the copied package: some tests intentionally
inspect source/assets or run a second isolated host workspace. Do not run these
files directly against an installed service directory.
