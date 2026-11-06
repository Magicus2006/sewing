import json

from django.http import HttpResponse


def manifest(request):
    data = {
        "name": "Швейный цех",
        "short_name": "Цех",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#F3F5F4",
        "theme_color": "#1D6B62",
        "lang": "ru",
        "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
    }
    return HttpResponse(json.dumps(data, ensure_ascii=False), content_type="application/manifest+json")


def service_worker(request):
    # Кэширования данных нет: сервис-воркер нужен только для установки на экран.
    js = "self.addEventListener('install',()=>self.skipWaiting());\nself.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));\nself.addEventListener('fetch',()=>{});\n"
    return HttpResponse(js, content_type="application/javascript")
