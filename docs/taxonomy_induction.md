# Taxonomy Induction

Пайплайн обогащает локальный каталог формата v0 игровыми характеристиками. Словарь содержит 31 характеристику в восьми фасетах. TF-IDF + жанры работает отдельно и поддерживает тот же интерфейс ранжирования, который использует продукт. [Контракт v0](06_parallel_work.md) · [Issue #13](https://github.com/ardont/recomendation-yandex-playings/issues/13) · [Issue #3](https://github.com/ardont/recomendation-yandex-playings/issues/3) · [Issue #5](https://github.com/ardont/recomendation-yandex-playings/issues/5)

## Воспроизведение

Вход — 32 синтетические игры из `work/data` на коммите `c69ac23`. Исследование каталога использовано для выбора полей входа и разделения исходных тегов платформы и ML-характеристик. Источником игровых текстов и тегов для прогона служит эта тестовая фикстура. [Фикстура](https://github.com/ardont/recomendation-yandex-playings/blob/c69ac23d1413b88ba875c734a58a3f0063e53405/data/fixtures/dev_catalog.json) · [Исследование](https://github.com/ardont/recomendation-yandex-playings/blob/c62128eca526bcd41b37953414c08e7fdfcc559c/docs/research/catalog_research.md)

Из корня `work/ml` с Python 3.11 или новее.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-taxonomy.txt
git fetch origin work/data
mkdir -p .cache
git show c69ac23d1413b88ba875c734a58a3f0063e53405:data/fixtures/dev_catalog.json > .cache/dev_catalog.json
.venv/bin/python -m src.taxonomy \
  --catalog .cache/dev_catalog.json \
  --review data/fixtures/taxonomy_induction_review.json \
  --labels data/fixtures/taxonomy_induction_labels.json \
  --output .cache/induction
```

При первом запуске скачивается фиксированная ревизия токенизатора и квантованной ONNX-модели multilingual MiniLM. Веса занимают около 118 МБ. Тексты обрабатываются локально на CPU. Второй запуск можно выполнить с `--offline`, когда файлы модели есть в локальном кеше Hugging Face. Векторы сохраняются в SQLite по хешу текста и версии модели. Прогон с пустым кешем векторов на Apple Silicon занял около 5 с и использовал до 0,76 ГБ RSS. [Карточка MiniLM и лицензия Apache 2.0](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)

Готовый прогон лежит в `data/fixtures/taxonomy_induction/`. Для локального каталога укажите его путь в `--catalog`. Путь вывода задаёт `--output` со значением по умолчанию `data/processed/`. Разметка и ручная проверка привязаны к входному набору, поэтому для нового каталога их можно подготовить отдельно. [Отчёт прогона](../data/fixtures/taxonomy_induction/report.md)

| Артефакт | Содержимое |
|---|---|
| [taxonomy.json](../data/fixtures/taxonomy_induction/taxonomy.json) | Словарь с версией, определениями, примерами, исключениями и подтверждёнными родителями. |
| [term_embeddings.npy](../data/fixtures/taxonomy_induction/term_embeddings.npy) | Матрица float32 с 384 столбцами. Порядок строк соответствует массиву `terms` в `clusters.json`. |
| [tag_similarity.csv](../data/fixtures/taxonomy_induction/tag_similarity.csv) | Попарный косинус между терминами. Заголовок и первый столбец содержат их ключи. |
| [clusters.json](../data/fixtures/taxonomy_induction/clusters.json) | Термины, исходные фрагменты, формы для модели, кластеры, подсказки фасетов и ручные решения. |
| [game_features.jsonl](../data/fixtures/taxonomy_induction/game_features.jsonl) | Строка на игру с плоскими `scores` для v0, `scores_by_group` для восьми фасетов, источниками `evidence` и массивом `unknowns`. |
| [report.md](../data/fixtures/taxonomy_induction/report.md) | Результаты, примеры, ошибки и контрольные суммы пяти файлов. |

## Извлечение и ручная проверка

В каждом описании и инструкции отбираются до двух ключевых слов и двух фраз длиной до трёх слов. Частотность считается на уровне игр. Сохраняются все исходные `source_tags`, леммы русских слов и явные синонимы из словаря. Для эмбеддинга используется исходная или утверждённая форма выражения. В `evidence` сохраняются ID игры, имя поля и исходный фрагмент.

Кластеры строятся методом average-linkage по расстоянию `1 − cosine`. На этой фикстуре при пороге 0,43 самый крупный кластер содержал 106 терминов. Порог 0,22 уменьшил его до 26 терминов и сохранил 95 одиночных кандидатов для дальнейшей проверки. Подсказки тегов основаны на средней близости терминов к определениям. Многозначные слова и широкие кластеры требуют просмотра исходных фрагментов.

1. Запустите пайплайн с нужным каталогом. В `clusters.json` просмотрите состав групп, исходные фрагменты и предложенные теги.
2. Добавьте решения в JSON для `--review`. В объекте `clusters` каждому проверенному ID сопоставьте `status`, `note` и, для `accepted`, существующий `tag_id`. Поле `synonyms` может перечислять термины этого кластера, которые после проверки оказались синонимами характеристики. Для неразобранных кластеров сохранится статус `pending`.
3. В `parents` задайте связи `дочерний_id → родительский_id` внутри одного фасета. Пайплайн проверяет существование тегов и отсутствие циклов. Для новых характеристик скопируйте и дополните исходный словарь, затем передайте его через `--taxonomy`. Баллы родителя и потомка вычисляются независимо. [Пример ручной проверки](../data/fixtures/taxonomy_induction_review.json) · [Исходный словарь](../src/taxonomy/seed.json)

## Разметка и оценка

Один фрагмент получает 40% от cosine к определению и 60% от максимального cosine к положительным примерам. Фрагмент участвует в выборе свидетельства, пока ближайшее исключение превосходит его балл максимум на 0,07. Для каждого тега берётся лучший подходящий фрагмент. Длинные предложения обрабатываются перекрывающимися токенными окнами. Каждый тег получает собственный результат, а тег с недостаточным свидетельством записывается в `unknowns`. Балл выражает сходство текста с характеристикой.

Ручные метки подтверждают текстовое свидетельство по 15 из 31 тега. Автор прогона подготовил их до просмотра модельных результатов. Порог 0,50 выбран по dev и применён к отдельным 12 тестовым играм. Кластеризация и предварительный словарь используют тот же синтетический корпус. Полученные метрики относятся к этому эксперименту. Для проверки переноса нужен разрешённый каталог и независимая разметка. [Ручные метки](../data/fixtures/taxonomy_induction_labels.json) · [Метрики и ошибки](../data/fixtures/taxonomy_induction/report.md)

## TF-IDF + жанры

Для базового ранжирования достаточно зависимостей `requirements-ml.txt`. `RecommendationEngine(catalog)` нормирует TF-IDF текста и multi-hot жанров. Профиль строится по лайкам, дизлайкам и выбранным жанрам. При равных результатах сохраняется порядок каталога. Аргумент `excluded_ids` исключает просмотренное. Передача строк `game_features.jsonl` через `features` добавляет отдельный блок таксономии. Игры без этого блока ранжируются по базовым признакам.

```python
import json
from pathlib import Path

from src.recommender.engine import RecommendationEngine

catalog = json.loads(Path(".cache/dev_catalog.json").read_text(encoding="utf-8"))
engine = RecommendationEngine(catalog)
profile = {"genres": ["race"], "likes": [], "dislikes": []}
print(engine.rank(profile, excluded_ids=set(), limit=5))
```

```sh
.venv/bin/python -m unittest discover -s tests -v
```
