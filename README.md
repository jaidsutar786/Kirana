# Kirana Django API

Django REST Framework API for shopkeeper registration, Super Admin approval,
JWT authentication, and tenant-scoped business onboarding. The existing custom
email-based Django user model is reused. A Django superuser (`is_superuser`)
is the Super Admin; public registration cannot create or promote one.

## Local setup (PowerShell)

Run commands from this backend folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Set `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` in `.env` to match
your PostgreSQL instance. The default database name is `kirana`. If you already
created the database in pgAdmin, Django still needs valid credentials to connect
before migrations can create the app tables. The Compose database is optional:

```powershell
docker compose up -d db
```

Then apply migrations, create the Super Admin using Django's built-in command,
and start the API:

```powershell
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

`createsuperuser` asks for the Super Admin email and password. It sets Django's
`is_staff` and `is_superuser` flags; those flags, not a public role field,
authorize Super Admin API access. The admin sign-in screen is
`http://localhost:5173/admin/login`. Use the same email/password created by
`createsuperuser`. Never expose the superuser password or `.env`.

The public health endpoint is `http://127.0.0.1:8000/api/health/`.

## Shopkeeper approval flow

1. A shopkeeper registers with an owner name, Indian mobile number, and
   password. The API normalizes the mobile number to `+91XXXXXXXXXX`.
2. The account and its registration application are saved as `PENDING`.
   Registration does not issue access or refresh tokens.
3. The shopkeeper cannot log in or call approved-shopkeeper APIs while pending.
4. A Super Admin signs in and approves or rejects the application. Rejection
   requires a reason.
5. Approved shopkeepers can sign in. They can then complete the existing
   business registration/onboarding flow.
6. Super Admins can suspend approved accounts and reactivate suspended ones.
   Suspension disables the user immediately and records an audit action.

The account status is independent from profile/business setup. The only Super
Admin role is an active Django superuser. Existing accounts receive
`APPROVED` as the migration default to preserve their prior access.

## Authentication

- Access JWTs are returned in JSON and used as `Authorization: Bearer <access>`.
- Refresh tokens use the HttpOnly `kirana_refresh` cookie, are rotated, and
  support blacklisting.
- Login accepts `identifier` (Indian mobile number for shopkeepers or the
  email of the Django Super Admin) and `password`.
- Shopkeeper statuses `PENDING`, `REJECTED`, and `SUSPENDED` are checked by the
  backend before any token is issued.
- Protected API permissions check account status on every request. Suspended
  accounts are made inactive, so existing access and refresh tokens stop
  working.
- Mutating auth requests use CSRF protection. Fetch `/api/auth/csrf/` first,
  send the returned value in `X-CSRFToken`, and keep cookies enabled.
- The default local email backend prints password-reset messages in the Django
  terminal. Configure `EMAIL_BACKEND`, `DEFAULT_FROM_EMAIL`, and `FRONTEND_URL`
  for real email delivery. Password reset by email applies only to accounts
  that have an email address.

## API endpoints

### Public

- `GET /api/health/`
- `GET /api/business-types/`
- `GET /api/auth/csrf/`
- `POST /api/auth/register/`
- `POST /api/auth/login/`
- `POST /api/auth/token/refresh/`
- `POST /api/auth/logout/`
- `POST /api/auth/forgot-password/`
- `POST /api/auth/reset-password/`

Registration request:

```json
{
  "owner_name": "Asha Patel",
  "mobile_number": "9876543210",
  "password": "StrongPassword123!",
  "confirm_password": "StrongPassword123!"
}
```

Successful registration returns `201` and no auth tokens:

```json
{
  "detail": "Registration submitted successfully. Your account is waiting for Super Admin approval.",
  "status": "PENDING",
  "application_id": "application-uuid"
}
```

Login request:

```json
{
  "identifier": "9876543210",
  "password": "StrongPassword123!"
}
```

Super Admin uses their `createsuperuser` email as the `identifier`. A correct
shopkeeper login before approval returns a status-specific `403` message and
does not issue tokens.

### Authenticated shopkeeper / account

- `GET /api/auth/me/`
- `POST /api/auth/change-password/`
- `GET /api/businesses/`
- `POST /api/businesses/`
- `GET /api/businesses/{id}/`
- `PATCH /api/businesses/{id}/`
- `GET /api/businesses/{id}/branches/`

Business and branch APIs require an active, approved shopkeeper with an active
business membership. A user's business data is tenant-scoped; inaccessible
businesses are returned as not found.

### Super Admin only (`Authorization: Bearer <access>`)

- `GET /api/admin/dashboard/` — database-backed totals and recent applications.
- `GET /api/admin/applications/pending/?search=&page=&page_size=`
- `GET /api/admin/applications/rejected/?search=&page=&page_size=`
- `GET /api/admin/applications/{application_id}/`
- `POST /api/admin/applications/{application_id}/approve/`
- `POST /api/admin/applications/{application_id}/reject/`
- `GET /api/admin/shopkeepers/approved/?search=&page=&page_size=`
- `GET /api/admin/shopkeepers/suspended/?search=&page=&page_size=`
- `POST /api/admin/shopkeepers/{user_id}/suspend/`
- `POST /api/admin/shopkeepers/{user_id}/reactivate/`

Reject request body:

```json
{
  "reason": "Please provide a valid shop address.",
  "admin_remarks": "Optional internal notes"
}
```

Only pending applications can be approved/rejected. These decisions store the
reviewer and timestamp. Account suspension/reactivation stores a separate
actor/action/timestamp record. List APIs use page-number pagination, default
10 rows per page, with a maximum `page_size` of 50.

## Frontend

From `KiranaFrontend`:

```powershell
npm install
npm run dev
```

Vite runs on port 5173 and proxies `/api` to Django at port 8000. Public routes
include `/register`, `/login`, and `/admin/login`. Super Admin pages are under
`/admin/dashboard`, `/admin/requests`, `/admin/shopkeepers`, and `/admin/rejected`.
Only the Super Admin dashboard is available to a Django superuser; approved
shopkeepers are kept in the existing protected shopkeeper/business area.

## Tests and checks

Backend tests use the project's SQLite test settings and do not require a live
PostgreSQL connection:

```powershell
python manage.py test accounts.tests accounts.tests_auth accounts.tests_approval businesses.tests core.tests --settings=config.test_settings
python manage.py check
python manage.py makemigrations --check --dry-run
```

Frontend:

```powershell
npm test
npm run lint
npm run build
```

The production/default Django database remains PostgreSQL. Before deployment,
set a unique secret, `DEBUG=False`, HTTPS, allowed hosts, CORS origins, and CSRF
trusted origins in the environment.

## Deploy backend with Render and Neon

The backend accepts a managed PostgreSQL connection string through
`DATABASE_URL`. In Render, connect the `jaidsutar786/Kirana` repository and
select the `main` branch. Set the build command to `bash build.sh` and the start
command to:

```text
gunicorn config.wsgi:application --bind 0.0.0.0:$PORT
```

Set these in the Render service's environment settings, not in Git:

- `DATABASE_URL`: the pooled Neon connection string; keep it private.
- `SECRET_KEY`: a newly generated Django secret.
- `DEBUG`: `False`.
- `ALLOWED_HOSTS`: the Render API hostname, without `https://`.
- `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, and `FRONTEND_URL`: set these
  after the frontend has a live URL.
- For a Capacitor Android app, allow the WebView origin `https://localhost` in
  both CORS and CSRF trusted origins, and set `AUTH_REFRESH_COOKIE_SAMESITE`,
  `CSRF_COOKIE_SAMESITE`, and `CUSTOMER_PORTAL_REFRESH_COOKIE_SAMESITE` to
  `None`. Secure cookies remain enabled when `DEBUG=False`.

`build.sh` installs dependencies, collects Django admin static files, and
applies migrations. Check `/api/health/` after deployment. Free hosting plans
can sleep or have limited backups; use them for testing, not business-critical
production data.
