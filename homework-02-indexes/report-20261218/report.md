# ДЗ №2. Производительность индексов

18 декабря 2026 года, 00:24 МСК. Все компоненты работали в Docker Desktop на одной машине под Windows. Docker Engine видел 20 логических процессоров и 7,61 ГиБ памяти. PostgreSQL 16, FastAPI, один процесс Uvicorn, httpx. Миллион синтетических анкет с повторяющимися русскими именами и фамилиями. [Генератор](../data.py) использует seed 42.

Запросы к `GET /user/search` с JWT проверялись по эталонным ответам. До каждой серии ID и порядок выдачи сверялись с SQL через `starts_with`. Для каждой комбинации выполнен один прогон. [Исходные метрики](summary.csv).

Число совпадений по парам префиксов — {('Гле', 'Фом'): 112, ('Зо', 'Шар'): 120, ('Вад', 'Чер'): 127, ('Лил', 'Кал'): 120}

Для каждого уровня после 15 с прогрева клиенты 60 с отправляли запросы по кругу. Время включает завершение начатых запросов. RPS и перцентили учитывают только корректные ответы.

Сначала использовалась схема ДЗ №1. Затем добавлен B-tree по фамилии и имени. Фамилия стоит первой из-за большего разнообразия фамилий. Обычный B-tree по полям TEXT при LC_COLLATE=C позволяет планировщику использовать индекс для префиксного LIKE. Индекс на lower() не соответствует регистрозависимому условию. Сортировка по id может потребовать отдельного шага.

~~~sql
CREATE INDEX users_search_prefix_idx
ON users (last_name, first_name);

~~~

| Серия | Клиенты | RPS | p50 мс | p95 мс | p99 мс | Ошибки |
|---|---:|---:|---:|---:|---:|---:|
| before | 1 | 24.925 | 39.77 | 43.45 | 46.22 | 0 |
| before | 10 | 74.916 | 116.59 | 206.66 | 232.59 | 0 |
| before | 100 | 74.87 | 1310.99 | 1629.09 | 1781.51 | 0 |
| before | 1000 | 52.948 | 14323.76 | 43568.08 | 57225.37 | 5 |
| after | 1 | 91.905 | 10.49 | 13.31 | 14.78 | 0 |
| after | 10 | 181.025 | 53.96 | 73.32 | 82.5 | 0 |
| after | 100 | 183.164 | 539.52 | 642.57 | 697.56 | 0 |
| after | 1000 | 107.532 | 7743.24 | 23073.55 | 33024.36 | 1 |

![Latency p95 (ms)](p95.png)

![Throughput (req/s)](rps.png)

## Изменение производительности
- 1 клиент — изменение RPS +268.7%, изменение p95 -69.4%.
- 10 клиентов — изменение RPS +141.6%, изменение p95 -64.5%.
- 100 клиентов — изменение RPS +144.6%, изменение p95 -60.6%.
- 1000 клиентов — RPS вырос в 2,03 раза. p95 снизился с 43,57 до 23,07 с. До индекса возникло 5 ошибок из 4 070 запросов (4 ReadError и 1 RemoteProtocolError), после — 1 RemoteProtocolError из 7 026. Причина транспортных ошибок не установлена.

## Выводы

Во всех четырёх планах параллельное сканирование таблицы сменилось на три Bitmap Index Scan и один Index Scan. При поиске «Гле» и «Фом» до индекса каждый из трёх участников сканирования отбрасывал в среднем 333 296 строк. С индексом PostgreSQL нашёл 112 строк через B-tree. Сортировка по ID сохранилась. Время выполнения четырёх отдельных SQL-запросов по EXPLAIN ANALYZE снизилось с 29,599–33,493 до 0,195–0,275 мс.

Для этих префиксов индекс ускорил API на всех ступенях. При переходе от 10 к 100 клиентам с индексом пропускная способность выросла лишь с 181 до 183 запросов/с, а p95 увеличился почти в девять раз. При 1 000 клиентах обе серии показали падение RPS и транспортные ошибки. Индекс не устранил перегрузку стенда. HTTP-замеры включают ожидание обработки, создание соединения с БД, сериализацию и передачу ответа. Вклад каждого этапа отдельно не измерялся.

## EXPLAIN before
~~~
CREATE UNIQUE INDEX users_pkey ON public.users USING btree (id)
CREATE UNIQUE INDEX users_identity_idx ON public.users USING btree (lower(first_name), lower(last_name), birth_date, city)
('Гле', 'Фом')
Gather Merge  (cost=31659.83..31674.07 rows=122 width=55) (actual time=30.309..32.143 rows=112 loops=1)
  Workers Planned: 2
  Workers Launched: 2
  Buffers: shared hit=5003 read=19479
  ->  Sort  (cost=30659.81..30659.96 rows=61 width=55) (actual time=28.474..28.476 rows=37 loops=3)
        Sort Key: id
        Sort Method: quicksort  Memory: 28kB
        Buffers: shared hit=5003 read=19479
        Worker 0:  Sort Method: quicksort  Memory: 28kB
        Worker 1:  Sort Method: quicksort  Memory: 27kB
        ->  Parallel Seq Scan on users  (cost=0.00..30658.00 rows=61 width=55) (actual time=0.560..28.352 rows=37 loops=3)
              Filter: ((first_name ~~ 'Гле%'::text) AND (last_name ~~ 'Фом%'::text))
              Rows Removed by Filter: 333296
              Buffers: shared hit=4929 read=19479
Planning:
  Buffers: shared hit=12
Planning Time: 0.127 ms
Execution Time: 32.171 ms
('Зо', 'Шар')
Gather Merge  (cost=31660.09..31675.96 rows=136 width=55) (actual time=30.027..31.784 rows=120 loops=1)
  Workers Planned: 2
  Workers Launched: 2
  Buffers: shared hit=5099 read=19383
  ->  Sort  (cost=30660.07..30660.24 rows=68 width=55) (actual time=27.977..27.979 rows=40 loops=3)
        Sort Key: id
        Sort Method: quicksort  Memory: 28kB
        Buffers: shared hit=5099 read=19383
        Worker 0:  Sort Method: quicksort  Memory: 27kB
        Worker 1:  Sort Method: quicksort  Memory: 28kB
        ->  Parallel Seq Scan on users  (cost=0.00..30658.00 rows=68 width=55) (actual time=0.588..27.859 rows=40 loops=3)
              Filter: ((first_name ~~ 'Зо%'::text) AND (last_name ~~ 'Шар%'::text))
              Rows Removed by Filter: 333293
              Buffers: shared hit=5025 read=19383
Planning Time: 0.079 ms
Execution Time: 31.814 ms
('Вад', 'Чер')
Gather Merge  (cost=31658.79..31666.03 rows=62 width=55) (actual time=31.270..33.460 rows=127 loops=1)
  Workers Planned: 2
  Workers Launched: 2
  Buffers: shared hit=5195 read=19287
  ->  Sort  (cost=30658.77..30658.85 rows=31 width=55) (actual time=29.373..29.376 rows=42 loops=3)
        Sort Key: id
        Sort Method: quicksort  Memory: 27kB
        Buffers: shared hit=5195 read=19287
        Worker 0:  Sort Method: quicksort  Memory: 28kB
        Worker 1:  Sort Method: quicksort  Memory: 28kB
        ->  Parallel Seq Scan on users  (cost=0.00..30658.00 rows=31 width=55) (actual time=0.355..29.247 rows=42 loops=3)
              Filter: ((first_name ~~ 'Вад%'::text) AND (last_name ~~ 'Чер%'::text))
              Rows Removed by Filter: 333291
              Buffers: shared hit=5121 read=19287
Planning Time: 0.077 ms
Execution Time: 33.493 ms
('Лил', 'Кал')
Gather Merge  (cost=31659.87..31674.34 rows=124 width=55) (actual time=27.748..29.569 rows=120 loops=1)
  Workers Planned: 2
  Workers Launched: 2
  Buffers: shared hit=5291 read=19191
  ->  Sort  (cost=30659.85..30660.00 rows=62 width=55) (actual time=25.959..25.962 rows=40 loops=3)
        Sort Key: id
        Sort Method: quicksort  Memory: 29kB
        Buffers: shared hit=5291 read=19191
        Worker 0:  Sort Method: quicksort  Memory: 28kB
        Worker 1:  Sort Method: quicksort  Memory: 27kB
        ->  Parallel Seq Scan on users  (cost=0.00..30658.00 rows=62 width=55) (actual time=0.809..25.836 rows=40 loops=3)
              Filter: ((first_name ~~ 'Лил%'::text) AND (last_name ~~ 'Кал%'::text))
              Rows Removed by Filter: 333293
              Buffers: shared hit=5217 read=19191
Planning Time: 0.079 ms
Execution Time: 29.599 ms

~~~

## EXPLAIN after
~~~
CREATE UNIQUE INDEX users_pkey ON public.users USING btree (id)
CREATE INDEX users_search_prefix_idx ON public.users USING btree (last_name, first_name)
CREATE UNIQUE INDEX users_identity_idx ON public.users USING btree (lower(first_name), lower(last_name), birth_date, city)
('Гле', 'Фом')
Sort  (cost=396.42..396.78 rows=147 width=55) (actual time=0.226..0.230 rows=112 loops=1)
  Sort Key: id
  Sort Method: quicksort  Memory: 33kB
  Buffers: shared hit=123
  ->  Bitmap Heap Scan on users  (cost=110.01..391.12 rows=147 width=55) (actual time=0.058..0.180 rows=112 loops=1)
        Filter: ((first_name ~~ 'Гле%'::text) AND (last_name ~~ 'Фом%'::text))
        Heap Blocks: exact=112
        Buffers: shared hit=123
        ->  Bitmap Index Scan on users_search_prefix_idx  (cost=0.00..109.97 rows=73 width=0) (actual time=0.031..0.032 rows=112 loops=1)
              Index Cond: ((last_name >= 'Фом'::text) AND (last_name < 'Фон'::text) AND (first_name >= 'Гле'::text) AND (first_name < 'Глж'::text))
              Buffers: shared hit=11
Planning:
  Buffers: shared hit=11
Planning Time: 0.161 ms
Execution Time: 0.275 ms
('Зо', 'Шар')
Sort  (cost=427.26..427.67 rows=164 width=55) (actual time=0.191..0.195 rows=120 loops=1)
  Sort Key: id
  Sort Method: quicksort  Memory: 34kB
  Buffers: shared hit=130
  ->  Bitmap Heap Scan on users  (cost=110.01..421.23 rows=164 width=55) (actual time=0.040..0.164 rows=120 loops=1)
        Filter: ((first_name ~~ 'Зо%'::text) AND (last_name ~~ 'Шар%'::text))
        Heap Blocks: exact=119
        Buffers: shared hit=130
        ->  Bitmap Index Scan on users_search_prefix_idx  (cost=0.00..109.97 rows=81 width=0) (actual time=0.028..0.028 rows=120 loops=1)
              Index Cond: ((last_name >= 'Шар'::text) AND (last_name < 'Шас'::text) AND (first_name >= 'Зо'::text) AND (first_name < 'Зп'::text))
              Buffers: shared hit=11
Planning:
  Buffers: shared hit=4
Planning Time: 0.096 ms
Execution Time: 0.222 ms
('Вад', 'Чер')
Sort  (cost=10.75..10.94 rows=74 width=55) (actual time=0.168..0.171 rows=127 loops=1)
  Sort Key: id
  Sort Method: quicksort  Memory: 35kB
  Buffers: shared hit=139
  ->  Index Scan using users_search_prefix_idx on users  (cost=0.42..8.46 rows=74 width=55) (actual time=0.014..0.144 rows=127 loops=1)
        Index Cond: ((last_name >= 'Чер'::text) AND (last_name < 'Чес'::text) AND (first_name >= 'Вад'::text) AND (first_name < 'Вае'::text))
        Filter: ((first_name ~~ 'Вад%'::text) AND (last_name ~~ 'Чер%'::text))
        Buffers: shared hit=139
Planning Time: 0.097 ms
Execution Time: 0.195 ms
('Лил', 'Кал')
Sort  (cost=400.33..400.70 rows=149 width=55) (actual time=0.204..0.207 rows=120 loops=1)
  Sort Key: id
  Sort Method: quicksort  Memory: 35kB
  Buffers: shared hit=131
  ->  Bitmap Heap Scan on users  (cost=110.07..394.95 rows=149 width=55) (actual time=0.066..0.181 rows=120 loops=1)
        Filter: ((first_name ~~ 'Лил%'::text) AND (last_name ~~ 'Кал%'::text))
        Heap Blocks: exact=120
        Buffers: shared hit=131
        ->  Bitmap Index Scan on users_search_prefix_idx  (cost=0.00..110.03 rows=74 width=0) (actual time=0.025..0.025 rows=120 loops=1)
              Index Cond: ((last_name >= 'Кал'::text) AND (last_name < 'Кам'::text) AND (first_name >= 'Лил'::text) AND (first_name < 'Лим'::text))
              Buffers: shared hit=11
Planning Time: 0.061 ms
Execution Time: 0.231 ms

~~~
