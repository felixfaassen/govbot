# One image for every Govbot command, such as govbot-laws and govbot-laws-index.
FROM python:3.12-slim
LABEL org.opencontainers.image.source=https://github.com/felixfaassen/govbot

COPY --from=ghcr.io/astral-sh/uv:0.12.9 /uv /usr/local/bin/uv
# no downloads: uv would put another Python in /root, which the govbot user cannot read
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PATH=/app/.venv/bin:$PATH
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY schemas ./schemas
COPY countries ./countries
COPY prompts ./prompts
COPY design ./design
RUN uv sync --locked --no-dev

# The laws index lives on a volume at /data; country.yaml paths such as data/nl/laws.sqlite
# resolve from /app, so /app/data points there. facts.sqlite lives on a volume at /facts.
RUN useradd --system --uid 10001 govbot \
    && mkdir /data /facts && chown govbot /data /facts && ln -s /data /app/data
USER govbot
VOLUME /data

EXPOSE 8001
CMD ["govbot-laws", "--country", "nl", "--http", "--host", "0.0.0.0", "--port", "8001"]
