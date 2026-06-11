# Деплой на VPS

## 1. Взять сервер
Hetzner (hetzner.com) → CX22 (~€4/мес) → Ubuntu 22.04

Для двух аккаунтов — просто запусти двух ботов в разных папках с разными config.py.
Один сервер, разные API ключи — BingX не банит за это.

## 2. Подключиться и установить Python

```bash
ssh root@<IP_СЕРВЕРА>
apt update && apt install -y python3 python3-pip screen
```

## 3. Загрузить файлы

С локальной машины:
```bash
scp bot.py config.py requirements.txt root@<IP>:~/xau-bot/
```

## 4. Установить зависимости

```bash
cd ~/xau-bot
pip3 install -r requirements.txt
```

## 5. Заполнить config.py

```bash
nano config.py
# Вставь API_KEY и SECRET_KEY
```

API ключи: BingX → аккаунт → API Management → Create API
Права: Futures Trading (Read + Trade)

## 6. Запустить бота в фоне через screen

```bash
screen -S xau-bot
python3 bot.py
# Ctrl+A, затем D — выйти из screen, бот остаётся работать
```

Вернуться к логам:
```bash
screen -r xau-bot
```

## 7. Второй аккаунт на том же сервере

```bash
mkdir ~/xau-bot2
cp ~/xau-bot/* ~/xau-bot2/
nano ~/xau-bot2/config.py  # другие API_KEY и SECRET_KEY
screen -S xau-bot2
cd ~/xau-bot2 && python3 bot.py
```

---

## Перед запуском — проверить

1. Убедись что плечо выставлено в аккаунте BingX на XAU-USDT → 500x
2. Проверь PRICE_DECIMALS и QTY_DECIMALS в config.py (для XAU обычно 2)
3. Сначала запусти с маленьким балансом — убедись что ордера выставляются правильно
4. Комиссия: через PostOnly ордера ты платишь maker rate (~0.020%)
   При VIP уровне можно получить 0% или rebate
