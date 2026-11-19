FROM python:3.11-slim-bookworm@sha256:a83ba18aef0f865b1a4a611c2cf460fe446f2795673bbb9fe43be570439e3b39
COPY requirements.txt /runner/requirements.txt
RUN python -m pip install --no-cache-dir -r /runner/requirements.txt
COPY pytest.ini entrypoint.py /runner/
RUN mkdir /workspace /generated /results && chmod 755 /runner /workspace /generated /results
ENV PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp TMPDIR=/tmp PYTHONPATH=/workspace
USER 10001:10001
WORKDIR /workspace
ENTRYPOINT ["python", "-s", "/runner/entrypoint.py"]
