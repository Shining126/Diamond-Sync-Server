# Diamond Sync Server v1.0.0

Backend web leggero, leggibile e altamente personalizzabile in **Python (FastAPI + SQLite + Jinja2)** per l'app Android **NamaStefano (Diamond Stock IA)**.

---

## Senso del Progetto

**Diamond Sync Server** nasce come alternativa semplice, trasparente e self-hosted rispetto a stack enterprise più pesanti (come Java/Spring), pensata specificamente per installazioni personali o con pochi utenti.

L'obiettivo è offrire all'app Android **NamaStefano** un server completo e immediato da capire, configurare e mantenere, capace di gestire:
- **Account basati su e-mail** con autenticazione JWT Bearer e password hashate in Argon2id;
- **Sincronizzazione offline-first dell'inventario** con revisione incrementale atomica e gestione conflitti ottimistica (`409 REVISION_CONFLICT`);
- **Configurazione app e sicurezza opt-in** della Gemini API Key cifrata a riposo (Fernet/AES);
- **Sincronizzazione immagine profilo** (PNG 256×256 full-bleed senza iniziali + metadati RGB + caching `ETag / 304`);
- **Interfaccia web completa** (sia per gli utenti finali che per l'amministratore), funzionante al 100% anche su rete locale senza CDN esterni.

---

## Funzionalità Principali

### API REST (`/api/v1/*`)
- **Autenticazione & Account:** `GET /api/v1/health`, `POST /api/v1/auth/register`, `POST /api/v1/auth/login` (`expires_at` in millisecondi UTC), `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout` (revoca `jti`).
- **Profilo & Avatar Sync:** `GET/PUT /api/v1/profile`, `PUT/GET /api/v1/profile/avatar` (validazione magic bytes PNG/JPEG/WebP ≤ 2 MB, SHA-256, `ETag` + `If-None-Match` → `304 Not Modified`, generazione PNG 256×256 con Pillow da 11 preset ufficiali o colore RGB).
- **Stock & Snapshot:** `GET /api/v1/sync/status`, `GET/PUT /api/v1/stock`, `PATCH /api/v1/stock/diff` (con middleware obbligatorio `X-HTTP-Method-Override: PATCH` per Android `HttpURLConnection`), `GET/POST/DELETE /api/v1/snapshots`.

### Web App (Desktop & Mobile)
- **Login Unificato (`/portal`) e Registrazione (`/register`):** un'unica pagina di accesso che riconosce automaticamente utenti normali e amministratori senza esporre pulsanti o pagine di login admin pubbliche.
- **Dashboard Utente (`/portal`):** barra laterale collassabile (drawer su mobile) con 5 viste dedicate:
  - *Panoramica* con stato live;
  - *Inventario Stock* con ricerca istantanea (codice, modello, memoria, colore), filtri, ordinamento e aggiunta/modifica/eliminazione articoli;
  - *Snapshot Storici* (ispezione e cancellazione);
  - *Profilo & Account* (nome, cognome, e-mail, studio immagine profilo con 11 preset/RGB/upload, cambio password ed eliminazione account protetta da password);
  - *Backup `.zip`* (esportazione e ripristino di `config.conf` + `stock.xlsx`).
- **Dashboard Admin (`/admin`):**
  - *Panoramica & Carico live:* CPU, RAM sistema, RAM processo Python, disco, spazio occupato da DB/log/backup/utenti, richieste/min e latenza media;
  - *Gestione Utenti (CRUD):* creazione, modifica, disabilitazione immediata (`403 ACCOUNT_DISABLED`), revoca sessioni JWT, ispezione con ricerca stock, download `.zip` ed eliminazione;
  - *Log del Server* (visualizzatore live con filtro livelli e download `.log`);
  - *Configurazione* (vista sicura di `config.toml`) e *Account & Password* (aggiornamento password admin persistito anche su `config.toml`).
- **UI Personalizzabile:** 12 temi chiari/scuri selezionabili dal menu e salvati nel browser, icone 100% SVG inline e supporto automatico per l'icona dell'app (`app/static/app-icon.svg` / `.png`).

---

## Installazione e Avvio Rapido

### Requisiti
- Python **3.11+** (testato su Python 3.13)

### Setup (Windows PowerShell)
```powershell
# 1. Crea l'ambiente virtuale e installa le dipendenze
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. Copia il file di configurazione di esempio e personalizza password e segreti
Copy-Item example\config.example.toml config.toml

# 3. Avvia il server
.\.venv\Scripts\python.exe run.py
# Oppure doppio clic su start_server.bat
```

### Modalità `debug` vs `production`
Configurabile in `config.toml` (`[server].mode`) oppure da riga di comando:
```powershell
.\.venv\Scripts\python.exe run.py --mode debug
.\.venv\Scripts\python.exe run.py --mode production
```
- **`debug`**: log dettagliati (`DEBUG`), trace SQL/HTTP (con segreti oscurati), documentazione interattiva `/docs` attiva.
- **`production`**: log essenziali (`INFO`), `/docs` e `/redoc` disabilitati, risposte di errore compatte.

### Connessione dall'App Android
- **Emulatore Android (AVD):** `http://10.0.2.2:8000`
- **Smartphone fisico su stessa Wi-Fi:** `http://<IP_LOCALE_PC>:8000` (con porta TCP `8000` aperta su firewall)
- **Browser locale:** `http://127.0.0.1:8000/portal` e `http://127.0.0.1:8000/register`

---

## Struttura del Repository

```text
NamaStefano-Server/
├── app/
│   ├── avatar.py             # Validazione immagini, SHA-256, 11 preset e generatore PNG 256x256
│   ├── backup_zip.py         # Export/Import NamaStefano_Backup_*.zip (config.conf + stock.xlsx)
│   ├── config.py             # Caricamento config.toml, override CLI/ENV e sync password admin
│   ├── database.py           # SQLite WAL, migrazioni automatiche, transazioni atomiche e stats
│   ├── errors.py             # Errori JSON standardizzati {"error": {"code", "message"}}
│   ├── logging_setup.py      # Logging abilitabile/rotante con oscuramento automatico segreti
│   ├── main.py               # Factory FastAPI, middleware e rilevamento icona app
│   ├── metrics.py            # Metriche reali CPU, RAM, disco, spazio server e latenza HTTP
│   ├── middleware.py         # X-HTTP-Method-Override: PATCH, Rate Limit 429, Cache-Control
│   ├── security.py           # Argon2id, JWT HS256, cifratura Fernet e cookie firmati
│   ├── routers/              # api_v1.py, portal_web.py, admin_web.py
│   ├── templates/            # Template HTML Jinja2 (base, portal, portal_login, register, admin)
│   └── static/               # style.css (12 temi + mobile-first) e app-icon.svg
├── example/
│   └── config.example.toml   # Template di configurazione sicuro per GitHub
├── tests/
│   └── test_server.py        # Suite completa di test pytest
├── run.py                    # Entrypoint server
├── start_server.bat          # Avvio rapido Windows
└── requirements.txt          # Dipendenze Python
```

> **Sicurezza Git:** `config.toml`, `data/`, `logs/`, `.venv/`, `agentics/` e tutti i file `*.pdf` / `*.db` sono esclusi automaticamente da `.gitignore`.

---

## Principali Bug Risolti durante lo Sviluppo (v1.0.0)

Durante i test reali su emulatore Android e browser desktop/mobile sono stati individuati e risolti i seguenti problemi:

1. **Transazione SQLite su `executescript()`:** Python `sqlite3` esegue un commit implicito prima di `executescript()`, causando `OperationalError: cannot commit - no transaction is active` all'avvio. Risolto separando l'inizializzazione schema e verificando `conn.in_transaction`.
2. **Leak & falsi positivi nel redaction dei log di debug:** le chiavi API dentro `conf_snapshot` in formato `chiave=valore` non venivano oscurate, mentre una regex troppo ampia oscurava anche il flag booleano `sync_gemini_api_key=false`. Risolto con pattern `word-boundary` dedicati e blocco automatico del pattern `AIza...`.
3. **Conflitto Jinja2 `stock.items` (HTTP 500 sul Portale):** in Jinja2 `stock.items` risolveva il metodo `dict.items()` di Python prima della chiave `"items"`. Risolto passando `stock_items` separatamente nel contesto.
4. **Crash dopo il logout (`UndefinedError: 'profile' is undefined`):** Jinja2 valuta i blocchi `{% block %}` anche all'interno di `{% if %}` condizionali. Risolto separando nettamente `portal_login.html` e `portal.html`.
5. **Registrazione diretta dall'app Android (`POST /api/v1/auth/register` → 404):** l'app inviava la registrazione via REST JSON oltre al link web `/register`. Implementato l'endpoint con validazione, rate limiting e rilascio immediato di JWT + `expires_at` in ms + oggetto `user`.
6. **Ritardo aggiornamento dati e saturazione log:** aggiunti header `Cache-Control: no-store`, polling live su `/portal/api/summary` e `/admin/api/users`, lettura efficiente dalla coda di `server.log` e soppressione dello spam SQL del polling metriche.
7. **Layout mobile, sidebar toggle e sicurezza accesso:** eliminati gli overflow orizzontali su smartphone (`360px–430px`), reso il pulsante menu un vero toggle (collassa/espande su desktop, drawer su mobile), rimossa la `X` superflua dalla sidebar, unificato il login su `/portal` eliminando ogni pulsante pubblico verso `/admin` e aggiunto il cambio password per l'amministratore.

---

## Aggiornamenti & Pacchetti Release (Windows `.msi` / Linux `.deb`)

### Verifica e Aggiornamento Automatico
Il server controlla l'ultima versione direttamente tramite le **GitHub Releases** di `Shining126/Diamond-Sync-Server`:
- **Da Dashboard Admin (`/admin#updates`):** verifica l'ultima release, mostra note di rilascio e download (`.msi` / `.deb`) e consente l'aggiornamento con 1 clic (esegue automaticamente il backup del DB prima di `git pull --ff-only` + `pip install`).
- **Senza Dashboard Admin (`admin.enabled = false` / automazioni):**
  - Da terminale / cron: `python run.py --check-update` e `python run.py --update`.
  - Via API headless (impostando `[updates].update_token` in `config.toml`): `GET /api/v1/system/update/check` e `POST /api/v1/system/update/apply` con `Authorization: Bearer <update_token>`.

### Installazione Rapida Linux (Script Automatico o `.deb`)
```bash
# Opzione 1: Script one-liner (installa Python, venv, clona il repo e attiva systemd)
curl -fsSL https://raw.githubusercontent.com/Shining126/Diamond-Sync-Server/main/packaging/linux/install.sh | sudo bash

# Opzione 2: Pacchetto Debian/Ubuntu (.deb scaricato dalla pagina Releases)
sudo apt install ./diamond-sync-server_1.0.0_all.deb
```

### Creare una nuova Release automatica su GitHub (Windows `.msi` + Linux `.deb`)
La workflow [release.yml](.github/workflows/release.yml) esegue i test e genera automaticamente l'installer Windows `.msi`, lo `.zip` portable e il pacchetto Linux `.deb` ad ogni nuovo tag `v*.*.*`:
```powershell
git tag v1.0.0
git push origin main --tags
```

---

## Test Automatici

```powershell
.\.venv\Scripts\pytest.exe -v
```

La suite copre modalità `debug`/`production`, flusso completo di sync Android, cifratura `gemini_api_key`, conflitti `409 REVISION_CONFLICT`, `X-HTTP-Method-Override: PATCH`, rate limiting `429`, registrazione API/web, Avatar Sync (`PUT/GET`, `ETag/304`, preset e RGB), Dashboard Utente (profilo, stock, backup `.zip`, auto-eliminazione) e Dashboard Admin (metriche, CRUD, cambio password).
