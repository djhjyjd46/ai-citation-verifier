# AI Citation Verifier

Открытый Python-инструмент без внешних зависимостей для **отбора реальных площадок-доноров под GEO-размещение**, очистки метрики **Citation Share** в ответах нейросетей (`ChatGPT`, `Claude`, `Perplexity`, `Google AI Overviews`, `Яндекс Алиса`) и поиска кластеров перепечаток.

## Зачем нужен этот модуль

Рейтинг видимости отвечает на вопрос *«кого нейросети советуют сейчас»* — для него достаточно прямых ответов моделей без очистки. Но как только бизнес или GEO-подрядчик переходит к вопросу **«на каких сторонних площадках размещаться, чтобы попасть в ответы ИИ»**, наивные выгрузки сносок из анализаторов ломают планирование бюджета.

Большинство парсеров приписывают все ссылки из ответа нейросети каждому упомянутому бренду. Проверка на открытом массиве из **399 живых ответов пяти ИИ-систем** по Беларуси показала три искажения, из-за которых в список «потенциальных доноров» попадает мусор:

1. **Завышение числа площадок в 6–23 раза.** До ~70% доменов в наивном отчёте `Citation Share` оказываются сайтами прямых конкурентов (где невозможно разместиться) или подборками, в которых целевого бренда вообще нет.
2. **Дубли поддоменов.** Поддомены вроде `ru.wadline.com` и `wadline.com` считаются двумя разными донорами.
3. **Эффект перепечатки (Syndication Multiplier).** Итоговую таблицу одного крупного рейтинга целиком дублируют деловые порталы (`neg.by`, `association.by`, `belretail.by`, `prodelo.by`). Вместо покупки 4–5 отдельных размещений выгоднее выйти в один первоисточник, который автоматически тиражируется на весь кластер.

Подробный разбор методики на открытых данных:
https://digitalpassport.by/research/effekt-perepechatki-i-metodika-rejtingov-ii-poiska

## Что делает `verify_citations.py`

1. **Отсекает нерелевантные домены:** исключает домены поисковых интерфейсов и собственные сайты/зеркала компаний (`company.by`, `company.group`).
2. **Схлопывает поддомены к корневому домену** с корректной обработкой составных зон (`.co.uk`, `.com.by`).
3. **Проверяет реальный текст каждой процитированной страницы** (с локальным дисковым кэшем и детектом CAPTCHA/Cloudflare/DDoS-Guard; для закрытых страниц применяет строгий fallback — ссылка должна стоять в одной строке ответа рядом с брендом).
4. **Автоматически находит кластеры перепечаток (Syndication Clusters)** — группы разных доменов, повторяющие один и тот же набор компаний, чтобы видеть первоисточники для размещения и не переплачивать за дубли.
5. **Сравнивает три модели расчёта на одном массиве ответов:**
   - **Naive (50/20/30)** — наивный подсчёт сносок без проверки текста страниц;
   - **Direct AI (70/30)** — чистая видимость по частоте рекомендаций и охвату ИИ-систем;
   - **Page-Verified External (50/20/30)** — чувствительность позиций при добавлении веса очищенных доноров.

## Быстрый старт

Требуется только Python `3.10+` (стандартная библиотека, `pip install` не нужен).

Отфильтровать реальных доноров прямо на открытом датасете CC BY 4.0:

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

## Интеграция в GEO-анализатор (`Citation Share` и подбор доноров)

Модуль подключается напрямую в существующий Python-пайплайн оценки видимости и подбора площадок:

```python
import re
from verify_citations import fetch_page_text, verify_citation_for_entity, detect_syndication_clusters, root_domain

patterns = [re.compile(r"\bmybrand\b", re.I)]
own_domains = {"mybrand.by", "mybrand.com"}
own_roots = {root_domain(d) for d in own_domains}

url = "https://portal.by/rating-2026"
cache = {url: fetch_page_text(url)}

is_real_donor, root_dom, method = verify_citation_for_entity(
    source_url=url,
    source_title="Рейтинг агентств 2026",
    answer_text=ai_answer_text,
    patterns=patterns,
    own_domains=own_domains,
    own_roots=own_roots,
    page_cache=cache,
)
# is_real_donor == True только если бренд реально подтверждён на странице или в той же строке ответа
```

## Формат входных данных

- `--input`: JSON-файл или HTTPS-ссылка со списком `answers` (каждый элемент: `engine`, `query`, `text`, `sources: [{url, title}]`).
- `--entities`: JSON-массив объектов `{"name": "Brand", "patterns": ["\\bbrand\\b"], "domains": ["brand.by"]}`.

## Лицензия

MIT — свободно используйте в коммерческих и открытых GEO-анализаторах с указанием авторства.
