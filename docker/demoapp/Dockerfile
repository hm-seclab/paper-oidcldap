# Minimal LDAP-only demo application for the OIDCLDAP test setup
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir ldap3 && useradd --system demoapp
COPY app.py /app/app.py

USER demoapp
EXPOSE 8000
CMD ["python", "/app/app.py"]
