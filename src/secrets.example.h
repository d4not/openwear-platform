// Copy this file to secrets.h and fill it in. secrets.h is never committed.
#pragma once

// Host of your server, without https:// (the watch connects over TLS, port 443).
#define DEFAULT_SERVER_URL ""

// Networks to try if the saved one fails: {"ssid", "password"}, {"ssid2", "password2"}
#define WIFI_FALLBACK_NETWORKS {"", ""}
