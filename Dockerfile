# KMGroup production image
FROM python:3.12-slim-bookworm AS builder

WORKDIR /app

# Use a domestic Debian mirror to reduce apt failures in mainland networks.
RUN echo 'deb https://mirrors.tuna.tsinghua.edu.cn/debian/ bookworm main' > /etc/apt/sources.list \
    && echo 'deb https://mirrors.tuna.tsinghua.edu.cn/debian-security/ bookworm-security main' >> /etc/apt/sources.list \
    && apt-get update --fix-missing \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

FROM python:3.12-slim-bookworm

WORKDIR /app

COPY --from=builder /root/.local /root/.local

COPY main.py .
COPY models.py .
COPY database.py .
COPY security.py .
COPY auth_session.py .
COPY product_service.py .
COPY seq_utils.py .
COPY import_utils.py .
COPY wechat_runtime.py .
COPY cache_utils.py .
COPY app_caches.py .
COPY audit_service.py .
COPY cache_warmup.py .
COPY requirements.txt .
COPY routers/ ./routers/
COPY static/ ./static/

# config/ is intentionally not copied. Inject secrets through environment
# variables or mount config/ as a volume at runtime.
RUN echo 'deb https://mirrors.tuna.tsinghua.edu.cn/debian/ bookworm main' > /etc/apt/sources.list \
    && echo 'deb https://mirrors.tuna.tsinghua.edu.cn/debian-security/ bookworm-security main' >> /etc/apt/sources.list \
    && apt-get update --fix-missing \
    && apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

ENV PATH=/root/.local/bin:$PATH
ENV APP_HOST=0.0.0.0
ENV APP_PORT=2006
ENV APP_DEBUG=false
ENV ENABLE_SCHEDULER=true

EXPOSE 2006

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "2006"]
