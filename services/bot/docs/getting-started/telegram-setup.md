# Telegram setup

Create the bot and find your numeric user ID before you configure it.

# Create the bot with BotFather

1. Open [@BotFather](https://t.me/BotFather) in Telegram and send `/newbot`.
2. Choose a name and a username (must end in `bot`).
3. Copy the token BotFather returns. It goes in `TELEGRAM_BOT_TOKEN`. Treat it as a secret.

# Find your numeric user ID

Send any message to [@userinfobot](https://t.me/userinfobot) (or a similar ID bot). It replies with your numeric ID, for example `123456789`. Put it in `TELEGRAM_ALLOWED_USER_ID`. This is the ID, not your `@username`. Updates from any other user are dropped silently.
