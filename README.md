# Social Network — первое ДЗ Highload Architect

Монолитное REST-приложение: регистрация пользователя, авторизация и просмотр анкеты по ID.

## Запуск

```bash
docker compose up --build
```

После запуска документация API доступна на http://localhost:8000/docs.

## Методы

- `POST /user/register` — создать пользователя;
- `POST /login` — получить JWT по `user_id` и паролю;
- `GET /user/get/{id}` — получить анкету с Bearer-токеном.

Пароли хранятся как Argon2-хеши. SQL-запросы параметризованы. ORM не используется.

## [ДЗ №2. Производительность индексов](homework-02-indexes/README.md)

При наличии Bearer-токена `GET /user/search?first_name=Але&last_name=Ива` возвращает анкеты по двум префиксам с учётом регистра в порядке возрастания ID.

## [ДЗ №3. Потоковая репликация PostgreSQL](homework-03-replication/README.md)

Отдельный стенд для сравнения чтения с primary и двух реплик, проверки кворума и ручного переключения при отказе.

