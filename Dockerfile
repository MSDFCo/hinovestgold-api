# --- Gold price web service ------------------------------------------------ #
FROM python:3.12-slim

# Don't buffer stdout/stderr (logs show up immediately) and don't write .pyc.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Install dependencies first so this layer is cached across code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code.
COPY app.py .

# Run as a non-root user (security: container can't touch host as root).
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 5000

# Production WSGI server. 2 workers, bound to all interfaces *inside* the
# container; the host/proxy decides what is actually exposed.
#   --timeout 30   : kill a worker stuck on a slow upstream
#   gthread        : threads handle the I/O-bound upstream fetch well
CMD ["gunicorn", "--bind", "0.0.0.0:5000", \
     "--workers", "2", "--threads", "4", \
     "--worker-class", "gthread", "--timeout", "30", \
     "app:app"]
