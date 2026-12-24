# Second Story Finance app image. Build from the repository root:  docker build -t ss-finance .
# Settings (DB_*, SS_ANALYTICS_*) are given when the container runs, never baked in: see deploy/README.md.
# The image never changes the database schema; run migrations as a separate step:  docker run ... ss-finance alembic upgrade head
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

# STREAMLIT_BROWSER_SERVER_ADDRESS only names the address Streamlit prints at start; setting it stops Streamlit
# calling checkip.amazonaws.com to find the server's public IP. Deploys may set the real host instead.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_BROWSER_SERVER_ADDRESS=localhost

# Tesseract reads receipt photos; without it the app asks for the amount by hand.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Exact, tested versions (requirements.lock), so every build installs the same set.
COPY requirements.lock .
RUN pip install -r requirements.lock

# Code is owned by root and only readable by the app user, so the running app cannot change itself.
COPY 2sc_finance_mvp/ ./
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app
USER app

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/full/_stcore/health', timeout=4)"
# serve.py wraps main.py and compresses Streamlit's static files (see serve.py).
CMD ["sh", "-c", "exec streamlit run serve.py --server.port=${PORT} --server.address=0.0.0.0"]
