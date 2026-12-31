"""Request heads with a fixed number of field lines, Host and Connection included."""
BROWSER = [
    b"User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    b"Accept: text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    b"Accept-Encoding: gzip, deflate, br, zstd",
    b"Accept-Language: en-US,en;q=0.9",
    b"Cache-Control: max-age=0",
    b"Cookie: session=8f14e45fceea167a5a36dedd4bea2543; theme=dark",
    b"Referer: https://www.example.com/catalogue/items?page=3",
    b"Sec-Fetch-Dest: document",
    b"Sec-Fetch-Mode: navigate",
    b"Sec-Fetch-Site: same-origin",
]
PROXY = [
    b"Sec-Fetch-User: ?1",
    b"Upgrade-Insecure-Requests: 1",
    b'Sec-CH-UA: "Chromium";v="143", "Not A(Brand";v="24"',
    b"Sec-CH-UA-Mobile: ?0",
    b'Sec-CH-UA-Platform: "Linux"',
    b"DNT: 1",
    b"Priority: u=0, i",
    b"X-Forwarded-For: 203.0.113.42",
    b"X-Forwarded-Proto: https",
    b"X-Forwarded-Host: www.example.com",
    b"X-Forwarded-Port: 443",
    b"X-Real-IP: 203.0.113.42",
    b"X-Request-ID: 0af7651916cd43dd8448eb211c80319c",
    b"Traceparent: 00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    b"Tracestate: vendor=t61rcWkgMzE",
    b"Via: 1.1 edge-17",
    b"X-Amzn-Trace-Id: Root=1-67891233-abcdef012345678912345678",
    b"CDN-Loop: edge",
    b"X-Client-Region: eu-central",
    b"X-Edge-Location: FRA56",
]
COUNTS = (2, 12, 32)


def fields(count):
    lines = (BROWSER + PROXY)[:count - 2]
    assert len(lines) == count - 2
    return b"".join(line + b"\r\n" for line in lines)
