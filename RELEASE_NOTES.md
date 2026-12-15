# Diamond Sync Server `v1.0.1` (Build 2)

Aggiornamento mirato della serie `1.0.x` che introduce la **personalizzazione completa dell'immagine profilo anche per gli account Amministratore**, allineando la Dashboard Admin alle funzionalità di Avatar Sync già disponibili nel Portale Utente e nell'app Android **NamaStefano**.

---

## Novità di questa versione

### Studio Immagine Profilo nella Dashboard Admin
Nella sezione **Account & Password** (`/admin#account`) è ora disponibile il pannello dedicato **Immagine Profilo Admin**, con sincronizzazione immediata verso il database, il Portale Utente e l'app mobile:

- **11 stili predefiniti (mesh-gradient):** generazione lato server di un PNG 256×256 con sfumatura a 3 toni ed hash SHA-256 automatico.
- **Colore personalizzato (RGB / HEX):** selettore colore visuale e campi `R / G / B` che derivano automaticamente una palette coerente a 3 toni.
- **Caricamento foto personalizzata:** supporto a immagini **PNG, JPEG e WebP** fino a **2 MB**, ritagliate al centro e normalizzate automaticamente in PNG 256×256 (rifiuto sicuro con errore `400 INVALID_IMAGE` per file non validi o troppo grandi).
- **Anteprima live nella Sidebar Admin:** l'avatar dell'amministratore compare nel footer della barra laterale (cliccabile per aprire subito *Account & Password*) e si aggiorna in tempo reale anche nella tabella *Gestione Utenti* senza ricaricare la pagina.
- **Sincronizzazione nativa con l'app Android:** l'avatar salvato dall'amministratore è immediatamente esposto sugli endpoint `/api/v1/profile`, `/api/v1/profile/avatar` (con supporto `ETag` / `304 Not Modified`) e `/admin/api/users/{id}/avatar`.

---

## Nuovi endpoint Admin API

- `POST /admin/api/avatar/preset` — applica uno degli 11 stili mesh-gradient all'account admin corrente.
- `POST /admin/api/avatar/rgb` — genera e salva lo sfondo PNG 256×256 a partire da `[R, G, B]` o `#RRGGBB`.
- `POST /admin/api/avatar/upload` — carica e normalizza una foto profilo personalizzata (`multipart/form-data`, max 2 MB).

---

## Come aggiornare da `v1.0.0`

- **Installazione da Git (Linux / Windows):** apri **Admin Dashboard → Aggiornamenti**, verifica la nuova versione tramite `version.json` e premi **Aggiorna ora** (crea automaticamente un backup del database prima di eseguire `git pull` e aggiornare le dipendenze), oppure usa l'endpoint headless `POST /api/v1/system/update/apply`.
- **Installer Windows (`.msi`):** scarica ed esegui `DiamondSyncServer-v1.0.1-windows-x64.msi`; l'aggiornamento mantiene i dati e la configurazione esistenti.
- **Pacchetto Debian / Ubuntu (`.deb`):** scarica `diamond-sync-server_1.0.1_all.deb` ed esegui:
  ```bash
  sudo apt install -y ./diamond-sync-server_1.0.1_all.deb
  sudo systemctl restart diamond-sync
  ```

---

## Pacchetti inclusi nella Release

- **`DiamondSyncServer-v1.0.1-windows-x64.msi`** — Installer nativo Windows 64-bit.
- **`DiamondSyncServer-v1.0.1-windows-x64-portable.zip`** — Versione portabile Windows senza installazione.
- **`diamond-sync-server_1.0.1_all.deb`** — Pacchetto Debian/Ubuntu con servizio `systemd`.
- **`install-linux.sh`** — Script di installazione automatica per server Linux.
