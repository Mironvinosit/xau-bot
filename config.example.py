# ─── КОНФИГ БОТА ─────────────────────────────────────────────────────────────
# Заполни API_KEY и SECRET_KEY из BingX → API Management

API_KEY    = "YOUR_API_KEY"
SECRET_KEY = "YOUR_SECRET_KEY"

SYMBOL          = "XAU-USDT"   # Gold Perpetual
LEVERAGE        = 500

# Отступ при выставлении ордеров на открытие (0.07%)
OPEN_OFFSET_PCT = 0.0007

# Порог переставления ордеров при движении fair price (0.01%)
REPLACE_THRESHOLD_PCT = 0.0001

# Доля доступной маржи на каждую сторону (49%)
MARGIN_FRACTION = 0.49

# Точность цены и количества для XAU-USDT (подправь под биржевые правила)
PRICE_DECIMALS  = 2
QTY_DECIMALS    = 2

# REST + WebSocket
REST_BASE = "https://open-api.bingx.com"
WS_URL    = "wss://open-api.bingx.com/market"
