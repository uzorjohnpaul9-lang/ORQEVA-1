$ip = (Invoke-RestMethod 'https://api.ipify.org' -TimeoutSec 15)
try {
    Invoke-RestMethod "https://www.duckdns.org/update?domains=orqeva&token=d929ce91-9b91-46b4-a780-b7e813857187&ip=$ip" -TimeoutSec 20 | Out-Null
} catch { }
