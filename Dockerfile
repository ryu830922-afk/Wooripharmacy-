FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py deliveryk.py orders.py ai_chat.py ai_settings.py chat_sessions.py shop_policy.py delivery_fee.py admin_auth.py rate_limit.py notifications.py web_push.py ./
COPY web ./web
COPY README_설치가이드.md ./

EXPOSE 8000
CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000}"]
