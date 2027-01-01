# Quiz Project API

Spring Boot REST API для створення та проходження тестів. Студенти реєструються,
проходять тести й переглядають результати; адміністратори керують користувачами,
предметами, тестами, запитаннями та результатами.

Frontend: [quizproject-web](https://github.com/vitaliilatysh/quizproject-web).
Публічний застосунок: [https://quizyourself.org/](https://quizyourself.org/).

## Поточна архітектура

Один кореневий Gradle-проєкт зі стандартною структурою:

```text
src/
├── main/
│   ├── java/ua/nure/latysh/quizzes/api/  # застосунок і функціональні пакети
│   └── resources/                       # application.yml та db/migration
└── test/
    ├── java/ua/nure/latysh/quizzes/api/  # тести й спільні контрактні перевірки
    └── resources/                       # тестова конфігурація та SQL fixtures
```

Gradle-конфігурація та lockfile розміщені в корені. `docs/` містить документацію,
`deploy/` — конфігурацію DigitalOcean, `.github/` — автоматизацію CI/CD.
Java-код організований за функціями:

| Пакет | Відповідальність |
| --- | --- |
| `identity` | авторизація, профіль, користувачі, ролі, статуси та refresh-сесії |
| `quiz` | каталог, предмети, рівні, запитання, відповіді та їх адміністрування |
| `attempt` | спроби, знімки запитань, дедлайни й завершення |
| `result` | результати, підсумки та адміністративні звіти |
| `admin` | HTTP-маршрути адміністрування |
| `security`, `config`, `observability`, `support` | захист, конфігурація, метрики та обробка помилок |

Сутності, репозиторії, сервіси та DTO розміщені поруч із відповідною функцією.
Транзакційні межі належать сервісам; один UTC `Clock` передається через конструктори.
Запис запитання повертає змінену сутність без повторного читання всього тесту.

Межі бізнес-пакетів перевіряє `FeatureArchitectureTest` через ArchUnit: залежності
між `identity`, `quiz`, `attempt` і `result` мають бути ациклічними, а кожна функція
працює лише зі своїми репозиторіями. Спроби отримують каталог через
`QuizAttemptSource`, користувача — через `UserLookup`. Звіти читають скалярні
проєкції через власний read-only `ResultRepository`, без завантаження сутностей.

Specification для каталогу, Strategy для rate limiting і Facade для спроб описані в
[архітектурних патернах](docs/backend-patterns.md).

## Технології

- Java 25, Spring Boot 4.2, Spring Security;
- Spring Data JPA / Hibernate, MySQL 8.4, Flyway;
- Spring Data Redis, JWT і ротація refresh-сесій;
- Micrometer / Prometheus, OpenAPI / Swagger UI;
- Gradle Wrapper, JUnit 6, Testcontainers, JaCoCo та SonarCloud.

Точні версії: [build.gradle](build.gradle),
[Gradle Wrapper](gradle/wrapper/gradle-wrapper.properties) та закомічені `gradle.lockfile`.
Перевизначення версій Tomcat і Jackson у `build.gradle` також входять до lockfile.

## Локальний запуск

Потрібні JDK 25, MySQL 8.4 і Redis. Наведений нижче приклад запускає базу та Redis
через Docker Engine; Compose v2 використовується в deployment-стеку.

~~~bash
docker run --detach --rm --name quiz-mysql \
  --publish 127.0.0.1:3306:3306 \
  --volume quizproject-dev-mysql:/var/lib/mysql \
  --env MYSQL_DATABASE=tests_db \
  --env MYSQL_USER=quiz_app \
  --env MYSQL_PASSWORD=local-db-password \
  --env MYSQL_ROOT_PASSWORD=local-root-password \
  mysql:8.4

docker run --detach --rm --name quiz-redis \
  --publish 127.0.0.1:6379:6379 redis:8.2.8-alpine
~~~

MySQL зберігає дані в локальному volume `quizproject-dev-mysql`; `--rm` видаляє
контейнер після зупинки, але залишає цей volume. Змінні `MYSQL_*` створюють базу
та користувача лише під час першої ініціалізації порожнього volume.

Дочекайтеся успішного виконання перевірки MySQL:

~~~bash
docker exec --env MYSQL_PWD=local-db-password quiz-mysql \
  mysql --protocol=TCP --host=127.0.0.1 --user=quiz_app \
  --database=tests_db --execute="SELECT 1"
~~~

Після цього запустіть API з кореня репозиторію:

~~~bash
export DB_URL="jdbc:mysql://localhost:3306/tests_db?characterEncoding=UTF-8&serverTimezone=UTC"
export DB_USERNAME="quiz_app"
export DB_PASSWORD="local-db-password"
export REDIS_HOST="localhost"
export JWT_SECRET="$(openssl rand -base64 32)"
export CORS_ALLOWED_ORIGINS="http://127.0.0.1:4173"
./gradlew bootRun
~~~

У Windows задайте ті самі змінні та виконайте `gradlew.bat bootRun`.
Flyway застосовує міграції під час запуску.

| Локальна адреса | Призначення |
| --- | --- |
| `http://localhost:8081/api/v1/quizzes` | публічний каталог |
| `http://localhost:8081/swagger-ui.html` | Swagger UI |
| `http://localhost:8081/v3/api-docs` | OpenAPI JSON |
| `http://localhost:9081/actuator/health/readiness` | readiness на окремому management-порту |

Для ізольованої розробки без Redis можна встановити `RATE_LIMIT_BACKEND=memory`,
`REDIS_HEALTH_ENABLED=false` і `READINESS_HEALTH_INDICATORS=readinessState,db`.
Цей режим розрахований на один екземпляр API.

### Локальний адміністратор

Міграції додають ролі та навчальні тести, але не створюють користувачів.
Зареєструйте `localadmin` із власним паролем через frontend або
`POST /api/v1/auth/register`; реєстрація завжди надає роль `student`.
Для цієї локальної бази призначте роль адміністратора:

~~~bash
docker exec --env MYSQL_PWD=local-db-password quiz-mysql \
  mysql --protocol=TCP --host=127.0.0.1 --user=quiz_app --database=tests_db \
  --execute="UPDATE users SET role_id = (SELECT id FROM roles WHERE name = 'admin') WHERE login = 'localadmin';"
~~~

Вийдіть і ввійдіть знову, щоб отримати JWT з новою роллю. Цей користувач також
підходить для локального Playwright-прогону frontend.

## Збірка і перевірки

~~~bash
./gradlew clean check integrationTest bootJar
~~~

- `check` запускає unit/contract-тести та вимагає **100% покриття рядків, методів і гілок**.
- `integrationTest` потребує Docker: Testcontainers піднімає MySQL і Redis,
  перевіряє Flyway-міграції, конкурентні операції, rate limits, кешування та HTTP-поведінку.
- `bootJar` створює executable JAR у `build/libs`.
- JaCoCo-звіти доступні в `build/reports/jacoco/test`.

Швидка перевірка без інтеграційного стека:

~~~bash
./gradlew check
~~~

Експорт контракту для frontend:

~~~bash
./gradlew test --tests '*OpenApiExportTest' --no-daemon
~~~

Результат: `build/openapi/openapi.json`. Frontend CI порівнює цей експорт
з актуального `main` зі своїм snapshot і згенерованими типами.

Залежності зафіксовані в кореневому `gradle.lockfile`.
Після ручної зміни залежностей оновіть lockfile локально через
`./gradlew dependencies --write-locks` і закомітьте його.
Завдання `dependencies` резолвить конфігурації застосунку; один прапорець
`--write-locks` без завдань не виконує повного оновлення. CI перевіряє наявні локи;
Dependabot оновлює їх разом із залежностями.

## Основні маршрути

| Метод і шлях | Призначення |
| --- | --- |
| `POST /api/v1/auth/register`, `POST /api/v1/auth/login` | створення акаунта / вхід, пара access і refresh token |
| `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout` | ротація токенів / відкликання сесії |
| `GET /api/v1/users/me`, `PUT /api/v1/users/me/password` | профіль / зміна пароля |
| `GET /api/v1/quizzes`, `GET /api/v1/quizzes/{id}` | каталог / окремий тест |
| `GET /api/v1/quizzes/summary` | кількість тестів і предметів із тестами |
| `POST /api/v1/quizzes/{id}/attempts` | початок спроби |
| `GET /api/v1/attempts/{id}`, `POST /api/v1/attempts/{id}/complete` | читання / завершення спроби |
| `GET /api/v1/results/me`, `GET /api/v1/results/me/summary` | історія / підсумки за всю історію |
| `/api/v1/admin/**` | операції ролі `ADMIN` |

Захищені маршрути приймають `Authorization: Bearer <token>`.
Каталог підтримує `search` і повторюваний `complexity`
(`low`, `medium`, `high`, `advanced`); пошук виконує база даних.
Публічний список і `/quizzes/summary` враховують лише тести із запитаннями.
Фільтрація відбувається до пагінації; порожні тести залишаються в адмінці для редагування.
Пряме читання тесту за ID зберігається, зокрема для наявних спроб.

Міграція V7 замінює незмінені початкові `Test1` і `Test2` двома навчальними
тестами українською: «Java: основи мови» (3 запитання) та «Java: масиви» (2 запитання).
Перед оновленням вона перевіряє всі метадані, запитання, відповіді та їх правильність.
Будь-яке редагування або конфлікт назви залишає весь відповідний тест без змін.
ID відповідей, їх правильність, знімки запитань у спробах і збережені бали не змінюються.

Колекції тестів, власних результатів, адміністративних користувачів і результатів
підтримують zero-based `page` і `size` (1–100, типово 20).
Відповідь — JSON-масив; метадані передаються в `X-Page-Number`, `X-Page-Size`,
`X-Total-Count` та `X-Total-Pages`. Без параметрів повертається сторінка `page=0&size=20`,
а не повна колекція. Ліміт 100 діє для кожного запиту; наступні записи потрібно
читати сторінками. Це також стосується `/admin/quizzes`.

Перед розгортанням цієї зміни оновіть фронтенд до версії з пагінацією
адміністративного списку тестів. Каталог, власні результати, користувачі та
адміністративні результати вже надсилають `page` і `size`. Довідники предметів,
рівнів і запитання окремого тесту залишаються окремими непагінованими ресурсами.

Помилки мають форму `{timestamp, status, error, message, path}`.
`X-Correlation-ID` пов'язує відповідь із записом у журналі.
Публічний каталог підтримує weak `ETag`, `If-None-Match` і `304 Not Modified`.

## Конфігурація

Джерело значень за замовчуванням — [application.yml](src/main/resources/application.yml).
`JWT_SECRET` обов'язковий; для MySQL і Redis потрібні доступні сервіси та відповідні облікові дані.

| Змінна | Типово | Призначення |
| --- | --- | --- |
| `JWT_SECRET` | обов'язкова | Base64 щонайменше з 32 випадкових байтів |
| `JWT_TTL` / `REFRESH_TOKEN_TTL` | `PT15M` / `P7D` | час життя access / refresh token |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:3000` | дозволені origin; для Vite задайте `http://127.0.0.1:4173` |
| `DB_URL` | локальний MySQL, база `tests_db` | JDBC URL |
| `DB_USERNAME` / `DB_PASSWORD` | `root` / порожній | облікові дані MySQL |
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD` | `localhost` / `6379` / порожній | підключення до Redis |
| `REDIS_CONNECT_TIMEOUT` / `REDIS_TIMEOUT` | `2s` / `2s` | таймаути Redis |
| `RATE_LIMIT_BACKEND` | `redis` | `redis` або локальний `memory` |
| `API_RATE_LIMIT_REQUESTS` | `120` | загальний ліміт запитів з однієї IP |
| `LOGIN_RATE_LIMIT_REQUESTS` | `5` | перевірки пароля одного акаунта з однієї IP |
| `LOGIN_RATE_LIMIT_CLIENT_REQUESTS` | `40` | входи, реєстрації та зміни пароля з однієї IP разом; не менше за попередній ліміт |
| `API_RATE_LIMIT_WINDOW` / `API_RATE_LIMIT_MAX_CLIENTS` | `PT1M` / `10000` | вікно / місткість in-memory лічильників |
| `TRUSTED_PROXY_CIDRS` | `127.0.0.1/32,::1/128` | довірені proxy для `X-Forwarded-For` |
| `REDIS_HEALTH_ENABLED` | `true` | перевірка Redis |
| `READINESS_HEALTH_INDICATORS` | `readinessState,db,redis` | склад readiness |
| `API_PORT` / `MANAGEMENT_PORT` | `8081` / `9081` | окремі API / Actuator конектори |
| `SWAGGER_UI_ENABLED` / `API_DOCS_ENABLED` | `true` / `true` | Swagger UI / OpenAPI |
| `HTTP_COMPRESSION_ENABLED` / `HTTP_COMPRESSION_MIN_RESPONSE_SIZE` | `true` / `1KB` | gzip |
| `PUBLIC_QUIZ_CACHE_MAX_AGE` | `PT1M` | TTL публічного каталогу |
| `SHUTDOWN_TIMEOUT` / `LOG_FORMAT` | `20s` / `logstash` | graceful shutdown / формат логів |

## CI/CD і залежності

| Workflow | Запуск | Перевірки / дія |
| --- | --- | --- |
| [CI](.github/workflows/ci.yml) | PR, push у `main`, вручну | Python-тести automation, Compose, unit/contract/integration-тести, покриття, JAR і OpenAPI artifact |
| [SonarQube analysis](.github/workflows/sonarqube.yml) | PR, push у `main`, вручну | JaCoCo, покриття Python-скриптів, SonarCloud і блокувальний quality gate |
| [Backend container delivery](.github/workflows/container.yml) | PR, push у `main`, вручну | Docker build, Trivy, smoke-тести MySQL/Redis і Compose; публікація образу з основної гілки |
| [Dependabot auto-merge](.github/workflows/dependabot-auto-merge.yml) | Dependabot PR | вмикає рідний auto-merge GitHub для patch/minor-оновлень |
| [DigitalOcean preflight](.github/workflows/digitalocean-preflight.yml) | вручну / зміни власних файлів у `main` | перевірка SSH і метаданих сервера |
| [Prepare existing DigitalOcean deployment](.github/workflows/digitalocean-prepare.yml) | вручну / зміни власних файлів у `main` | підготовка наявного Compose-стека та резервної копії |
| [Deploy to DigitalOcean](.github/workflows/deploy-digitalocean.yml) | автоматично після delivery з `main`; вручну для rollback | перевірка підпису й release gates, SSH rollout за digest |
| [Publish release](.github/workflows/release.yml) | вручну з `main` (`version`, необов'язкові `sha`, `title`, `notes`) | GitHub-реліз із тегом на коміті `main`, лише якщо його release checks успішні й тег ще не існує |
| [Production database backup](.github/workflows/database-backup.yml) | щодня о 02:20 UTC, зміни backup у `main`, вручну | зашифрований backup на 14 днів; порівняння таблиць і перевірка API на відновленій базі |
| [Production health](.github/workflows/production-health.yml) | кожні 15 хвилин, вручну | HTTPS, API, строк сертифіката й актуальність перевіреного backup; один GitHub-інцидент при відмові та push через ntfy, якщо задано `ALERT_NTFY_URL` ([налаштування](docs/database-recovery.md#phone-push-alerts-ntfy)) |

Для звичайного squash-мержа workflow може використати свіжий перевірений OCI artifact із PR.
Gate звіряє базовий коміт, повний Git tree, маркери CI/Sonar і digest образу.
Якщо кандидат непридатний, автоматично виконується повний конвеєр.
Перший rollout цієї автоматизації та зміни правил CI/deployment завжди проходять повністю.
У ручних запусках `force_full=true` примусово вмикає всі перевірки.
Умови, підписи та перевірка кандидата описані в [release candidates](docs/release-candidates.md).

Повний CI паралельно запускає unit/contract-тести з покриттям і пакуванням JAR,
integration-тести з власним Testcontainers-стеком та перевірки deployment/automation.
Обов'язкова перевірка `Java 25, MySQL, Redis and manifests` проходить лише після
успіху всіх трьох jobs; помилка, скасування або пропуск будь-якого з них блокує її.
У container workflow MySQL і Redis запускаються до Trivy, тому ініціалізація баз
відбувається під час сканування. Перед smoke-тестами перевіряється готовність обох.
Паралельно готується OCI archive для `amd64`/`arm64` зі SBOM і provenance.
Після успіху підготовки й перевірок publisher копіює готовий образ у GHCR,
звіряє digest і source SHA обох платформ, оновлює теги та підписує digest.
У PR та ручних запусках з інших гілок копіювання перевіряється локально в OCI layout.
Публікація дозволена лише з `main`. Тимчасовий artifact зберігається один день.

Container delivery також перевіряє OCI-кандидат із підписаним образом фронту через
Playwright. Перед production gate звіряє результат із фактично запущеним фронтом;
rollout повторює перевірку digest під спільним серверним блокуванням.
Точні умови кешування й повторних перевірок: [image-pair gate](docs/image-pair-gate.md).

Після деплою окремий job формує [звіт про тривалість](docs/deployment-timing.md):
час від мержа до продакшну, очікування до поточної спроби, rollout та окремі
перевірки. JSON artifact зберігається 90 днів; повтори, пропуски й відкати мають
окремі статуси. Формування звіту виконується після завершення rollout.

SonarCloud потребує `SONAR_TOKEN`; job пропускається для запусків від `dependabot[bot]`.
Гейт покриття залишається в CI. Повний Sonar-аналіз використовує JaCoCo для Java
та `build/python-coverage.xml` для deployment/automation-скриптів.
Для ручного аналізу запустіть **SonarQube analysis → Run workflow**;
для повторення локально відтворіть обидва кроки збору покриття з workflow, потім виконайте
`./gradlew --init-script .github/sonar.init.gradle jacocoTestCoverageVerification sonar`.
Sonar-плагін і його налаштування підключаються лише цим init script; звичайні
`check`, `integrationTest` і `bootJar` не завантажують scanner. Обов’язковий
Sonar quality gate у workflow збережений.

CI має окремі кеші Gradle для unit- та інтеграційних job. Лише успішні push/ручні
запуски в `main` зберігають кеш після завершення job; PR лише читають його.
Ключ містить тип job, платформу, build/lock-файли, wrapper, налаштування JDK action
та коміт. Наступні коміти відновлюють сумісний кеш і можуть його доповнити;
невдалий job не може зайняти ключ неповним кешем.

Sonar має окремий кеш залежностей Gradle та аналізаторів `~/.sonar/cache`.
Успішний аналіз у `main` оновлює кеш для поточного коміту; PR лише читають його.
Ключ враховує JDK action, wrapper, build/lock-файли та Sonar init script.
Відсутність кешу запускає звичайне завантаження; результат quality gate залишається
обов’язковим.

Dependabot auto-merge вмикає рідний auto-merge GitHub лише для patch- і minor-оновлень
(за `update-type` з `dependabot/fetch-metadata`); major-оновлення лишаються відкритими для ручного рев'ю.
GitHub робить squash, коли пройдуть усі перевірки, які вимагає ruleset гілки `main`.
Потрібно: увімкнений **Allow auto-merge**, ruleset з обов'язковими перевірками і Dependabot secret
`DEPENDABOT_AUTOMERGE_TOKEN` (fine-grained PAT з `contents`, `pull-requests` і `workflows` на запис;
останнє потрібне для оновлень GitHub Actions).
Мерж від імені цього токена запускає звичайні push-workflows, тож публікація і deployment ідуть як після будь-якого мержа.

## Контейнер і DigitalOcean

~~~bash
docker build -t quizproject-api:local .
~~~

Production працює на Droplet `quiz-project-prod` через Docker Compose:
API + MySQL + Redis; Caddy і frontend належать окремому репозиторію.
Публічний `/api` проксується до API; база, Redis і management-порт залишаються
внутрішніми. Production Compose вимикає Swagger UI та OpenAPI.

Delivery публікує `ghcr.io/vitaliilatysh/quizproject:main` і `sha-<commit>`
для `linux/amd64` та `linux/arm64`, додає SBOM/provenance і підписує digest через cosign.

Production deploy автоматичний: після успішного Backend container delivery на `main`
**Deploy to DigitalOcean** перевіряє cosign-підпис, чекає (до 25 хвилин) на успішні CI
і SonarQube analysis для того самого коміту та розгортає образ за digest. Якщо будь-яка
перевірка впала або була пропущена, deploy блокується. Якщо `main` уже пішов далі,
старіший запуск нічого не розгортає: новіший коміт розгорне себе сам.

Ручний запуск лишається для повторного deploy або rollback:

1. Відкрийте **Actions → Deploy to DigitalOcean → Run workflow**.
2. Оберіть `main`, `environment=production`; `image_tag` можна залишити порожнім
   для `sha-<commit>` вибраної версії або вказати старіший опублікований тег.
3. Якщо зміна потребує нового API в обох компонентах, спершу змерджіть backend
   і дочекайтеся його deploy, потім frontend.

У GitHub environment потрібні variable `DO_HOST` та secrets `DO_SSH_KEY`,
`DO_KNOWN_HOSTS`. Variables `DO_SSH_USER` і `DO_SSH_PORT` необов'язкові:
типові значення — `deploy` і `22`. Паролі та JWT залишаються на сервері.

Спільний серверний lock координує обидва репозиторії. При невдалому rollout
скрипт намагається відновити попередній image/configuration; результат rollback
теж перевіряється. Перший deployment без попереднього release не має такого
відкату; дані зберігаються. Відкат образу не відкочує Flyway-міграції.
Після rollout workflow перевіряє публічний API через `DO_PUBLIC_ORIGIN`. Якщо до
deploy продакшн був здоровий, а після нього ні, попередній образ автоматично
повертається (з повторною перевіркою підпису), а запуск лишається червоним.
Інструкції: [DigitalOcean deployment](docs/digitalocean-deployment.md) і
[резервне копіювання та відновлення](docs/database-recovery.md).

Для щоденного backup додайте `BACKUP_AGE_IDENTITY` у backend environment
`production` і збережіть копію ключа окремо від Droplet. Покриття резервними
копіями починається після першого успішного workflow; інструкція вище описує
налаштування, перевірку відновлення та обмеження розкладу GitHub Actions.

## Архівування та історія спроб

`DELETE /api/v1/admin/quizzes/{id}` архівує тест: він зникає з публічного
каталогу, пошуку, підсумків і списку адміністрування. Нові спроби та редагування
архівного тесту недоступні; повторне архівування повертає `404`.
Уже розпочаті спроби можна завершити до дедлайну, а завершені залишаються
в особистих та адміністративних звітах.

Спроба зберігає назву тесту на момент початку, тексти запитань і варіантів,
правильність та вибір користувача у власному snapshot. Подальше перейменування
тесту, редагування чи видалення запитання не змінює цю історію.
Архів зберігає унікальну назву тесту та посилання на предмет; видалення такого
предмета повертає `409`. Відновлення архіву й остаточне очищення окремими API
поки не реалізовані.

Міграція V8 переносить доступні назви й старі вибрані відповіді до snapshot.
Дані, видалені до міграції, відновити неможливо. Для старих спроб без snapshot
запитання копіюються з наявного каталогу; відсутність старого запису вибору
залишається невідомою (`selected = NULL`), а не перетворюється на «не вибрано».
Нові завершення записують `TRUE` або `FALSE` для кожного варіанта.
Таблиця `results` залишається для сумісності зі старою схемою; новий код
зберігає вибір у `attempt_questions`.

V8 додає колонки без видалення старих, проте попередні версії застосунку
не враховують архів і нове місце збереження вибору. Після використання
архівування відкат має виконуватися на версію з підтримкою цього життєвого
циклу; звичайний відкат образу на старий код не зберігає нову семантику.

## Безпека та спостережуваність

- Паролі зберігаються як salted PBKDF2-HMAC-SHA256; застарілі записи оновлюються під час входу.
- У базі зберігається SHA-256 hash refresh token; ротація має replay-захист.
  Якщо відповідь на refresh загубилася, замінений token можна подати ще раз протягом хвилини;
  пізніше повторне використання відкликає сесію.
- Logout, зміна пароля й блокування акаунта відкликають серверні сесії.
- Redis забезпечує спільні атомарні ліміти; його відмова дає контрольований `503`.
- Завершення спроби перевіряє власника, snapshot, дедлайн і відповіді;
  блокування захищає від подвійного результату.
- Структуровані JSON-логи містять `X-Correlation-ID`; Prometheus на management-порту
  надає HTTP/JVM/Redis та бізнес-метрики; у продакшні їх збирає Grafana Alloy
  ([docs/production-metrics.md](docs/production-metrics.md)).
- Flyway-міграції з `src/main/resources/db/migration` входять до JAR.
  Для наявної схеми без `flyway_schema_history` потрібні резервна копія,
  звірка схеми та окремий baseline перед першим запуском Flyway.

