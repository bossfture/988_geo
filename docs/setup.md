# Развертывание «Магазины рядом»

## 1. Подготовка бота в MAX

1. Верифицируйте организацию на платформе MAX для партнёров
   (доступно юрлицам РФ; ИП и самозанятые пока не допускаются).
2. Создайте бота, получите токен, пройдите модерацию карточки (до 48 часов).
3. Сохраните токен в `.env` как `MAX_BOT_TOKEN`.

## 2. Сервер

```bash
sudo apt update && sudo apt install -y python3-pip nginx
git clone https://github.com/ВАШ_ЮЗЕРНЕЙМ/shops-nearby.git /opt/shops-nearby
cd /opt/shops-nearby
pip install -r requirements.txt
cp .env.example .env   # заполните значения
```

Запуск через systemd (`/etc/systemd/system/shops-nearby.service`):

```ini
[Unit]
Description=Shops Nearby (MAX bot + mini app)
After=network.target

[Service]
WorkingDirectory=/opt/shops-nearby
EnvironmentFile=/opt/shops-nearby/.env
ExecStart=/usr/bin/env uvicorn app:app --host 0.0.0.0 --port 8000
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now shops-nearby
```

## 3. HTTPS

nginx на 443 с сертификатом Let's Encrypt (certbot) или Минцифры.
Самоподписанные сертификаты платформа MAX не принимает.

Пример конфига nginx (проксирование на порт 8000):

```nginx
server {
    listen 443 ssl;
    server_name ваш-домен.ру;
    ssl_certificate     /etc/letsencrypt/live/ваш-домен.ру/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/ваш-домен.ру/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

## 4. Вебхук

```bash
curl -X POST "https://platform-api2.max.ru/subscriptions" \
  -H "Authorization: $(grep MAX_BOT_TOKEN .env | cut -d= -f2)" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://ваш-домен.ру/webhook",
       "update_types": ["message_created", "bot_started"],
       "secret": "значение_WEBHOOK_SECRET_из_.env"}'
```

Проверяйте поле `success` в ответе. Секрет проверяется сервером
в заголовке `X-Max-Bot-Api-Secret` каждого входящего запроса.

## 5. Мини-приложение

В настройках бота укажите URL: `https://ваш-домен.ру/app`.

## 6. Проверка

1. Откройте `https://ваш-домен.ру/admin`, войдите, добавьте пару точек.
2. Напишите боту в MAX, отправьте геопозицию — придёт список с маршрутами.
3. Откройте мини-приложение кнопкой бота — увидите ближайшие точки.
