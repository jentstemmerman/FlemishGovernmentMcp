FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN python -m pip install --no-cache-dir maxminddb==3.3.0 && useradd --uid 10002 --create-home --shell /usr/sbin/nologin policy
COPY policy.py update_geoip.py /srv/
USER 10002:10002
EXPOSE 8080
CMD ["python", "/srv/policy.py"]
