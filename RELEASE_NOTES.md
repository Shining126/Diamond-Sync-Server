## Diamond Sync Server v1.0.0 (Build 1)

Prima release stabile del backend **Python (FastAPI + SQLite + Jinja2)** per l'app Android **NamaStefano (Diamond Stock IA)**.

### Novità Principali

- **Contratto REST API Completo (`/api/v1/*`):**
  - Registrazione e autenticazione via e-mail + JWT Bearer (`POST /api/v1/auth/register`, `/login`, `/refresh`, `/logout`), password hashate con **Argon2id** e scadenze `expires_at` in millisecondi UTC.
  - Sincronizzazione completa del profilo e cifratura a riposo (**Fernet/AES**) opt-in della `gemini_api_key`.
  - Sincronizzazione inventario smartphone con deduplicazione su chiave logica, transazioni atomiche SQLite WAL, controllo ottimistico `409 REVISION_CONFLICT` e middleware `X-HTTP-Method-Override: PATCH`.
  - Gestione Snapshot storici (`GET/POST/DELETE /api/v1/snapshots`).
- **Sincronizzazione Immagine Profilo (PNG 256×256 & RGB):**
  - Endpoint binari `PUT/GET /api/v1/profile/avatar` con validazione magic bytes (PNG/JPEG/WebP ≤ 2 MB), SHA-256, `ETag` e caching `304 Not Modified`.
  - 11 stili mesh-gradient ufficiali, generatore PNG 256×256 da colore RGB custom con Pillow e upload foto personalizzate dal Portale Utente.
- **Interfaccia Web Completa (Desktop & Mobile-First):**
  - **Login Unificato (`/portal`)** che riconosce automaticamente utenti normali e amministratori senza esporre pagine o pulsanti admin pubblici.
  - **Dashboard Utente (`/portal`):** sidebar collassabile, panoramica live, ricerca/filtri/gestione inventario stock, snapshot, modifica profilo/nome/email/password/avatar, auto-eliminazione account e import/export backup `.zip` (`config.conf` + `stock.xlsx`).
  - **Dashboard Admin (`/admin`):** statistiche in tempo reale (CPU, RAM, disco, spazio occupato DB/log/utenti, req/min e latenza), CRUD completa utenti, visualizzatore log, configurazione, cambio password admin e controllo aggiornamenti tramite `version.json`.
  - **12 temi personalizzati** (chiari e scuri) e icone 100% SVG inline funzionanti offline su LAN.
- **Altamente Personalizzabile (`config.toml`):**
  - Modalità `debug` vs `production`, interruttore logging, rotazione file, oscuramento automatico segreti, rate limiting (`429 RATE_LIMITED`) e aggiornamenti headless (`--check-update`, `--update`, `update_token`).

### Pacchetti Inclusi in questa Release

- **Windows:** `DiamondSyncServer-v1.0.0-windows-x64.msi` (installer) e `DiamondSyncServer-v1.0.0-windows-x64-portable.zip`
- **Linux (Debian/Ubuntu/Raspberry Pi):** `diamond-sync-server_1.0.0_all.deb` e `install-linux.sh`
