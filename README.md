# AI Citation Verifier

Открытый Python-инструмент без внешних зависимостей для проверки реального **Citation Share** в ответах нейросетей (`ChatGPT`, `Claude`, `Perplexity`, `Google AI Overviews`, `Яндекс Алиса`) и выявления эффекта перепечатки отраслевых рейтингов.

## Зачем нужен этот модуль

Большинство GEO-анализаторов считают внешние цитирования и `Citation Share` **наивно**: если в одном ответе нейросети упомянуты 6 компаний и приложено 12 ссылок, все 12 доменов приписываются каждой из 6 компаний.

Проверка на открытом датасете из **399 живых ответов пяти ИИ-систем** по Беларуси показала три системных искажения:

1. **Завышение внешних доменов в 6–23 раза.** До ~70% «внешних площадок» бренда в наивном отчёте оказываются сайтами его прямых конкурентов или подборками, где самого бренда вообще нет.
2. **Дубли поддоменов.** Поддомены вроде `ru.wadline.com` и `wadline.com` считаются двумя независимыми источниками.
3. **Эффект перепечатки (Syndication Multiplier).** Итоговую таблицу одного крупного рейтинга целиком дублируют деловые порталы (`neg.by`, `association.by`, `belretail.by`, `prodelo.by`). В итоге одна таблица превращается в 5 отдельных доменов и сдвигает середину сводного рейтинга на 3–10 позиций.

Подробный разбор методики на открытых данных опубликован в исследовании:
https://digitalpassport.by/research/effekt-perepechatki-i-metodika-rejtingov-ii-poiska

## Что делает `verify_citations.py`

1. **Исключает домены поиска и собственные зеркала компании** (например, `company.by` и `company.group`).
2. **Схлопывает поддомены к корневому домену** с корректной обработкой составных зон (`.co.uk`, `.com.by`).
3. **Проверяет реальный текст каждой процитированной страницы** (с дисковым кэшем и детектом CAPTCHA/Cloudflare/DDoS-Guard; для заблокированных страниц использует строгий fallback — ссылка должна стоять в одной строке ответа рядом с брендом).
4. **Автоматически находит кластеры перепечаток (Syndication Clusters)** — группы разных доменов, повторяющие один и тот же набор компаний.
5. **Сравнивает три методики на одном массиве ответов:**
   - **Naive (50/20/30)** — без проверки страниц и схлопывания поддоменов;
   - **Direct AI (70/30)** — чистая частота рекомендаций и охват ИИ-систем без веса перепечаток;
   - **Page-Verified External (50/20/30)** — сводный расчёт с очищенными внешними доменами.

## Быстрый старт

Требуется только Python `3.10+` (стандартная библиотека, `pip install` не нужен).

Воспроизвести проверку прямо на открытом датасете CC BY 4.0:

```bash
python verify_citations.py \
  --input https://digitalpassport.by/ratings/digital-agencies-belarus-2027-raw.json \
  --entities entities.belarus-digital.sample.json \
  --cache citation_url_cache.json \
  --output report.json \
  --markdown report.md
```

Повторный запуск без сетевых запросов (по сохранённому кэшу):

```bash
python verify_citations.py \
  --input digital-agencies-belarus-2027-raw.json \
  --entities entities.belarus-digital.sample.json \
  --cache citation_url_cache.json \
  --no-fetch
```

Запуск модульных тестов:

```bash
python -m unittest test_verify_citations.py -v
```

## Интеграция в любой GEO-анализатор (`Citation Share`)

Встроенный модуль можно подключить напрямую в существующий Python-пайплайн анализа видимости:

```python
import re
from verify_citations import fetch_page_text, verify_citation_for_entity, detect_syndication_clusters, root_domain

patterns = [re.compile(r"\bmybrand\b", re.I)]
own_domains = {"mybrand.by", "mybrand.com"}
own_roots = {root_domain(d) for d in own_domains}

url = "https://portal.by/rating-2026"
cache = {url: fetch_page_text(url)}

is_real, root_dom, method = verify_citation_for_entity(
    source_url=url,
    source_title="Рейтинг агентств 2026",
    answer_text=ai_answer_text,
    patterns=patterns,
    own_domains=own_domains,
    own_roots=own_roots,
    page_cache=cache,
)
# is_real == True только если бренд действительно найден на странице или в той же строке ответа
```

## Формат входных данных

- `--input`: JSON-файл или HTTPS-ссылка со списком `answers` (каждый элемент: `engine`, `query`, `text`, `sources: [{url, title}]`).
- `--entities`: JSON-массив объектов `{"name": "Brand", "patterns": ["\\bbrand\\b"], "domains": ["brand.by"]}`.

## Лицензия

MIT — свободно используйте в коммерческих и открытых GEO-анализаторах с указанием авторства.
