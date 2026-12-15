# Diamond Sync Server `v1.0.2` (Build 3)

Aggiornamento correttivo e di rifinitura che risolve il bug di accesso per gli utenti promossi al ruolo **Amministratore**, integra l'icona ufficiale nell'eseguibile Windows e semplifica la distribuzione Windows lasciando esclusivamente il pacchetto **Portable `.zip`**.

---

## Correzioni e Novità

### Fix ruolo duale Admin + Utente normale
In precedenza, quando un utente veniva promosso al ruolo `Admin`, all'accesso veniva portato nella Dashboard Admin senza avere accesso diretto alle proprie impostazioni personali (nome, cognome, e-mail, marchio attivo, tema app, chiave API Gemini, inventario stock, snapshot e backup), oppure riscontrava disallineamenti tra cookie di sessione `/portal` e `/admin`.

- **Navigazione laterale unificata:** sia nella **Dashboard Admin** (`/admin`) che nel **Portale Utente** (`/portal`), gli amministratori vedono ora **entrambe** le sezioni nella sidebar nella stessa scheda:
  - **Pannello di Controllo (Admin):** Panoramica & Carico, Gestione Utenti, Log del Server, Configurazione, Account & Password, Aggiornamenti.
  - **Il Tuo Spazio Utente:** Panoramica Personale, Inventario Stock, Snapshot Storici, Profilo & Impostazioni, Backup `.zip`.
- **Sessioni sincronizzate:**
  - Un utente normale promosso ad Admin mentre è già connesso al Portale può accedere subito a `/admin` senza dover rieseguire il login.
  - Un Admin autenticato può sempre aprire `/portal`, modificare profilo/impostazioni app, caricare l'avatar e gestire il proprio inventario senza essere bloccato dal cookie.
  - Modificando e-mail o password dal Portale Utente, vengono aggiornati anche il cookie admin e (per l'admin principale) `config.toml`.

### Nuova icona ufficiale per `DiamondSyncServer.exe` & solo Portable su Windows
- **Icona Diamond Sync integrata:** generata l'icona multi-risoluzione `app/static/app-icon.ico` (16×16 → 256×256) fedele al logo ufficiale (sfondo sfumato celeste/blu con diamante bianco) e incorporata direttamente nell'eseguibile `DiamondSyncServer.exe`.
- **Solo versione Portable `.zip` su Windows:** rimosso l'installer `.msi` (che installava in `Program Files` causando blocchi di scrittura sui file di configurazione/database) per offrire una distribuzione Windows pulita, immediata e pronta all'uso da qualsiasi cartella.

---

## Pacchetti inclusi nella Release

- **`DiamondSyncServer-v1.0.2-windows-x64-portable.zip`** — Versione portabile Windows 64-bit con icona ufficiale Diamond Sync (estrai e avvia `DiamondSyncServer.exe`).
- **`diamond-sync-server_1.0.2_all.deb`** — Pacchetto Debian/Ubuntu con servizio `systemd`.
- **`install-linux.sh`** — Script di installazione automatica per server Linux.
