# The image for Netprobe v2, with the code inside it
#
#     docker build -t plaintextpackets/netprobe:test .
#
# The program for the optional speed test. It isn't part of Netprobe's code and has its own license, the LGPL,
# so its license and where to find its source code come with it. The checksums are on its release page.
FROM --platform=$BUILDPLATFORM python:3.11-slim-trixie AS librespeed
ARG TARGETARCH
WORKDIR /opt/librespeed
RUN python - "$TARGETARCH" <<EOF
import hashlib, io, sys, tarfile, urllib.request
VERSION = "1.0.15"
FILES = {
    "amd64": ("amd64", "78c94e6e9cdd69bc4c3fb393ef12a132363a0e9b3f725c5cfd193de5b66e11de"),
    "arm64": ("arm64", "ebba182d9bc9cda28f2e1c3be829d71acd2440d4794b7aa7998ce4e40e8a2f0f"),
    "arm": ("armv7", "57a758b81cd48cef43c072d059813fc69a5983a4bef6955ea1078163ef562288"),
}
name, checksum = FILES[sys.argv[1]]
project = "https://github.com/librespeed/speedtest-cli"
content = urllib.request.urlopen(f"{project}/releases/download/v{VERSION}/librespeed-cli_{VERSION}_linux_{name}.tar.gz", timeout=60).read()
if hashlib.sha256(content).hexdigest() != checksum:
    sys.exit("The LibreSpeed program isn't the one that was tested")
with tarfile.open(fileobj=io.BytesIO(content)) as archive:
    for member in ("librespeed-cli", "LICENSE"):
        archive.extract(member, filter="data")
with open("SOURCE.txt", "w") as file:
    file.write(f"librespeed-cli {VERSION} is an unmodified, separate program, licensed under the GNU LGPL 3.0 (see LICENSE and GPL-3).\nIts source code: {project}/archive/refs/tags/v{VERSION}.tar.gz\n")
EOF
RUN cp /usr/share/common-licenses/GPL-3 . && chmod 755 . librespeed-cli && chmod 644 LICENSE GPL-3 SOURCE.txt

FROM python:3.11-slim-trixie

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=on

WORKDIR /app
COPY requirements.txt .

# Without ca-certificates, every web connection would fail
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y setuptools wheel

COPY --from=librespeed /opt/librespeed /opt/librespeed
COPY LICENSE .
COPY netprobe netprobe
RUN chmod -R a+rX /app && python -m compileall -q netprobe

# Prometheus and Grafana wait for this before their first start
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD ["test", "-f", "/tmp/netprobe-ready"]

# The user's folder is only read for its settings. It may be a copy of v1, whose code mustn't be used
ENTRYPOINT ["python", "-m", "netprobe", "/config"]
