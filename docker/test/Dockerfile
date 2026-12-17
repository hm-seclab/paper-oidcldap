# End-to-end test of the OIDCLDAP test setup
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir requests ldap3
COPY e2e.py /test/e2e.py

ENTRYPOINT ["python", "/test/e2e.py"]
