# phone-wakeword — wake word pe telefon, ca în keyword-bot

Un wake word pe orice telefon Android: aplicația trimite microfonul în timp real
la un server Python care ascultă cu **Alkove Spot** (recunoaștere de cuvânt-cheie
locală, offline, fără ASR, fără cloud) și trimite o notificare **Telegram** (sau
ntfy) când aude cuvântul.

```
Telefon (app "Phone Wakeword") ──TCP 9011, PCM 16 kHz──▶ server Python (Alkove Spot) ──▶ Telegram / ntfy
```

Audio-ul nu se salvează nicăieri: trece prin detector în timp real și e aruncat.
Pe server iese doar mesajul de notificare.

---

## 1. Ce-ți trebuie

- un server Linux (VPS sau PC din rețea) cu Python 3.10–3.12 și internet
  (prima pornire descarcă modelele Alkove, ~5 MB, în `~/.cache/alkove`)
- un telefon Android 8+ (minSdk 26)
- un bot Telegram: token de la [@BotFather](https://t.me/BotFather) și chat id-ul tău
- portul TCP 9011 accesibil din telefon către server (sau Tailscale / VPN)

---

## 2. Serverul — pas cu pas

### 2.1 Instalare

```bash
git clone <URL_REPO> phone-wakeword && cd phone-wakeword/server
python3.12 -m venv venv
venv/bin/pip install -r requirements.txt
```

### 2.2 Configurare

```bash
cp config.example.yml config.yml
nano config.yml
```

Minim de schimbat:

```yaml
wake:
  words: ["computer"]        # wake word-ul tău: orice cuvânt sau frază (poți pune mai multe)
  langs: ["ro", "en"]        # limba în care le pronunți
notify:
  backend: telegram
  telegram:
    bot_token: "123456:TOKEN_DE_LA_BOTFATHER"
    chat_id: "123456789"
```

**Alege-ți wake word-ul:** nu e fix — pui în `wake.words` orice cuvânt sau
frază („computer", „jarvis", „hei assistant", numele tău) și în `wake.langs`
limba în care îl pronunți. Nu se antrenează nimic: Alkove Spot compilează
cuvântul local la pornire. Exemplul din repo e „computer"; schimbă-l cu al tău.

**Cum iei `chat_id`:** scrie `/start` botului tău din Telegram, apoi:

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | grep -o '"chat":{"id":[-0-9]*'
```

### 2.3 Verificare (fără telefon)

```bash
# încarcă modelele și compilează wake word-ul din config.yml
venv/bin/python wakeword_bot.py --check

# test offline: orice wav spus cu cuvântul tău -> raw 16 kHz, apoi selftest
ffmpeg -i wake.wav -ar 16000 -ac 1 -f s16le wake.raw
venv/bin/python wakeword_bot.py --selftest wake.raw
# -> hits: [{'words': ['computer'], 'score': -0.79}]  (cod 0 = trezit, 1 = nu)
```

### 2.4 Pornire

```bash
venv/bin/python wakeword_bot.py -c config.yml
```

Logul arată `listening on 0.0.0.0:9011`, iar la conectarea telefonului
`phone connected from <ip>`; la detecție: `WAKE words=[...] score=...` și
`NOTIFY ok`.

Deschide portul în firewall (ex. `ufw allow 9011/tcp` sau regula din security
group-ul VPS-ului).

### 2.5 Ca serviciu systemd (pornește la boot)

```bash
sudo cp server/wakeword-bot.service /etc/systemd/system/
# ajustează căile din unitate dacă nu ai instalat în /opt/phone-wakeword
sudo systemctl daemon-reload
sudo systemctl enable --now wakeword-bot
journalctl -u wakeword-bot -f
```

---

## 3. Aplicația de pe telefon

### Varianta A — APK gata compilat

`apk/phone-wakeword.apk` este în repo:

```bash
adb install -r -g apk/phone-wakeword.apk
```

(sau copiază fișierul pe telefon și deschide-l, permițând instalarea din surse
necunoscute).

### Varianta B — build din sursă

Deschide folderul `android/` în Android Studio și apasă **Run**, sau:

```bash
cd android
ANDROID_HOME=/cale/la/android-sdk gradle assembleDebug
# -> app/build/outputs/apk/debug/app-debug.apk
```

### Folosire

1. Deschide **Phone Wakeword**.
2. Scrie IP-ul serverului și portul (9011) în câmpurile din ecran.
3. Apasă **Pornește** și acceptă permisiunile de microfon + notificări.
4. Statusul trebuie să devină `Live`; slider-ul e amplificarea microfonului
   (1–16×, util dacă telefonul stă mai departe).
5. Pe server apare `phone connected from <ip>`.

Ține serviciul viu în fundal: **Setări → Aplicații → Phone Wakeword → Baterie →
Fără restricții** (Unele telefoane mai cer și „Autostart” / „Rulează în fundal”).

---

## 4. Test end-to-end

Cu serverul pornit și telefonul conectat (sau fără telefon, cu un fișier raw):

```bash
# fără telefon: trimite un raw 16 kHz în server, în cadre de 20 ms
python3 tools/feed.py <IP_SERVER> 9011 wake.raw
```

Spune cuvântul în telefon → în 1–2 s vine mesajul Telegram
`🔔 Wake word: computer (score -0.69) — Microfon`.

---

## 5. Tuning

| Setare în `wake:` | Efect |
|---|---|
| `words` | wake word-ul tău: lista de cuvinte/fraze care trezesc. Fiecare se compilează din lexiconul limbii |
| `langs` | limba pronunției: `["ro"]`, `["en"]`, sau ambele dacă pronunțați cu accent |
| `min_words` | câte cuvinte distincte din listă în `arm_window` declanșează. `1` = oricare; `2` = mai strict, mai puține false positive |
| `score_threshold` | pragul Spot (log-prob, implicit `-1.2`). Mai mic (ex. `-1.5`) = mai sensibil; mai mare (ex. `-1.0`) = mai strict |
| `arm_window` | secunde în care trebuie să apară cuvintele (implicit 4 s) |
| `cooldown_seconds` | pauză între două notificări pentru același cuvânt |

- **Cuvinte scurte** („stop”, „mergi”) pot da false positive: folosește
  `min_words: 2` cu două cuvinte sau un cuvânt mai lung/deosebit.
- **Fraze de 2+ cuvinte**: pune toate cuvintele în `words` și `min_words` egal cu
  numărul lor (sau mai mic dacă vrei să trezească la oricare).
- **Număr de notificări**: `min_words: 1` + `score_threshold: -1.2` e punctul de
  pornire din keyword-bot; reglează după vocea și telefonul tău.

---

## 6. Probleme frecvente

| Simptom | Fix |
|---|---|
| nu apare `phone connected` în log | IP/port greșit în app; firewall/security group pe 9011; telefonul și serverul să se vadă (aceeași rețea sau VPN) |
| `Live` în app, dar nimic nu se trezește | `score_threshold` prea mare → scade-l; cuvântul nu e pronunțat cum îl are lexiconul (`langs` greșit); vorbește mai clar; verifică cu `--selftest` pe înregistrarea ta |
| false positive | crește `score_threshold` spre `-1.0`, sau `min_words: 2`, sau `cooldown_seconds` mai mare |
| app moare în fundal | Baterie → Fără restricții; pornire automată permisă (producători chinezești) |
| portul e public | oricine poate trimite audio în el (doar cuvântul configurat declanșează, dar consumă CPU) — pune-l după firewall sau Tailscale și schimbă `listen.host` în `127.0.0.1`/IP-ul Tailscale |
| `--check` eșuează la descărcarea modelelor | serverul nu are internet la prima pornire; modelele Alkove se cache-ază în `~/.cache/alkove` |

---

## 7. Cum funcționează intern

- **App-ul** (`android/`): `AudioRecord` la 16 kHz (sau 48 kHz → mediat la 16 kHz),
  PCM s16le mono în cadre de 20 ms, trimis pe TCP cu reconectare automată;
  serviciu foreground cu wake lock ca să nu fie oprit de Android.
- **Serverul** (`server/wakeword_bot.py`): ascultă pe TCP, taie în blocuri de
  30 ms și le dă la `alkove.Listener` (Spot, context `anywhere`); fereastră
  glisantă de cuvinte trezite → dacă numărul de cuvinte distincte ≥ `min_words`
  și a trecut cooldown-ul → notificare. Ultima conexiune câștigă (o singură sursă
  activă).
- Zero ASR, zero cloud: potrivirea se face local pe 16 kHz; consum ~2% dintr-un
  nucleu per flux audio.

## Structura repo

```
README.md
server/wakeword_bot.py        serverul (TCP → Spot → notificare)
server/config.example.yml     configurația exemplu
server/requirements.txt       dependențe Python
server/wakeword-bot.service   unit putem systemd
tools/feed.py                 trimite un raw 16 kHz în server (test fără telefon)
android/                      sursa aplicației Android (compilează cu Gradle/Android Studio)
apk/phone-wakeword.apk        APK gata compilat
```

## Licență

MIT.
