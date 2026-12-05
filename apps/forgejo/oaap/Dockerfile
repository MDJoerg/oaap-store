# Der Dienst `oaap` im Paket forgejo: der Ablagen-Konnektor (RFC-0121 §3.5).
# Nur Standardbibliothek. Multi-Arch-Basis (ADR-0005: amd64 und arm64).
FROM python:3.13-slim

# Debians Sicherheitskorrekturen beim Bau (RFC-0071 §16).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin oaap

WORKDIR /srv
# ACHTUNG: Jedes neue Modul muss hier stehen (einzeln, nicht COPY .).
COPY app.py stores.py setup_door.py /srv/
COPY mcpdoor /srv/mcpdoor

USER 10001
EXPOSE 8000
ENV PYTHONUNBUFFERED=1
CMD ["python3", "/srv/app.py"]
