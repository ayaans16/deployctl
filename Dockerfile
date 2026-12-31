FROM python:3.11-slim

# git is used to label releases with the project's commit. the mounted project
# is usually owned by a different user, so mark it as safe to read.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /workspace

WORKDIR /app

COPY pyproject.toml ./

COPY app ./app

RUN pip install --no-cache-dir .

WORKDIR /workspace

ENTRYPOINT ["deployctl"]

CMD ["--help"]
