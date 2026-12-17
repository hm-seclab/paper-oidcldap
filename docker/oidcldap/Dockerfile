# OIDCLDAP service, built from the repository root (build context ..)
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1
RUN useradd --system --home-dir /opt/oidcldap oidcldap \
    && install -d -o oidcldap -g oidcldap /var/log/oidcldap

WORKDIR /opt/oidcldap
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src

USER oidcldap
# The configuration is expected at /etc/oidcldap/config.yaml
CMD ["python", "src/oidcldap.py", "--loglevel", "info"]
