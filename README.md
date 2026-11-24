# Research Shorts Bot

Current hosted configuration: **one Short per day at 08:00 IST**, with long videos disabled. Saral advertises one output per user per day. A real dry run also generates an output and uses the hosted allowance; avoid a dry run and a scheduled run on the same day.

Every day, automatically:

1. **Finds** the most interesting new AI / ML / deep-learning papers (Hugging Face Daily Papers upvotes + fresh arXiv papers in cs.LG, cs.AI, cs.CL, cs.CV, stat.ML), skipping anything already posted.
2. **Makes the videos on Saral AI using your own Saral account.** Same as clicking through saral.democratiseresearch.in yourself: **1 vertical Short per day**. No AI keys needed; Saral's servers do the work.
3. **Writes titles, descriptions and tags** from Saral's own script. Saral opens every reel with a hook built on a specific finding from the paper; the bot turns that into the title and adds the search words people type ("LLMs", "AI Agents", "Diffusion Models"), plus author credits and the paper link.
4. **Uploads to your YouTube channel**, scheduled through the day (India time): one Short at 08:00 IST; long videos are disabled.

It runs free on **GitHub Actions** (a cloud machine GitHub lends you), so your PC doesn't need to be on.

---

## One-time setup (about 25 minutes)

### 1. Put this folder on GitHub
1. Create a GitHub account, then click **New repository** (for example, `research-shorts-bot`), set to **Public**. Public repos get unlimited free Actions minutes. Your passwords go in encrypted *secrets*, which nobody can see, even in a public repo.
2. Upload every file in this folder, including the hidden `.github` folder. Use **uploading an existing file** and drag the whole folder in, or use GitHub Desktop.

### 2. Give your Saral account a password
You sign in to Saral with Google, and the bot can't click Google's login, so it needs an email + password for **the same account**:
1. Open saral.democratiseresearch.in → **Sign up** (not "Sign in").
2. Enter **the same Gmail address** you use with Google sign-in, and choose a new password.
   Saral links that password to your existing account: same account, same history. You can still use Google sign-in too.
3. Log out and check that **email + password** login works.

### 3. Connect your YouTube channel (for uploading)
1. Open https://console.cloud.google.com, then **New project** (for example, `shorts-bot`).
2. **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.
3. **OAuth consent screen** (may be called Google Auth Platform → Branding / Audience):
   - User type **External**, fill in an app name and your email.
   - Under **Audience / Test users**, add your Gmail.
   - Click **Publish app** (set it to *In production*). **Important:** in *Testing* mode Google expires the login after 7 days and uploads stop.
4. **Credentials → Create credentials → OAuth client ID → Desktop app** → **Download JSON**.
5. On your PC, inside this folder:
   ```bash
   pip install google-auth-oauthlib
   python scripts/get_youtube_token.py path/to/the-downloaded-file.json
   ```
   A browser opens: pick the account that owns the **Ronak Tiwari** channel. If you see *"Google hasn't verified this app"*, click **Advanced → Go to (your app)**; it's your own app. The script prints three values.

(This is a login to your *own* channel, not an AI key, and it costs nothing.)

### 4. Add the secrets
GitHub repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Value |
|---|---|
| `SARAL_EMAIL` | your Saral Gmail address |
| `SARAL_PASSWORD` | the password from step 2 |
| `YT_CLIENT_ID` | printed in step 3 |
| `YT_CLIENT_SECRET` | printed in step 3 |
| `YT_REFRESH_TOKEN` | printed in step 3 |
| `GEMINI_API_KEY` | *optional*: a free key from aistudio.google.com gives sharper titles. Without it, titles come from Saral's script. |

### 5. Test run (nothing gets uploaded)
**Actions** tab → **Daily research shorts** → **Run workflow** (leave *Dry run* ticked). When it finishes, open the run → **Artifacts → output-…** to download the videos. Each one has a `.json` next to it with the title, description and tags it would use. These videos will also appear in your Saral dashboard.

### 6. Go live
Nothing else to do: it runs every night at 00:45 India time and schedules that day's uploads. To post right away, use **Run workflow** with *Dry run* unticked.

---

## If the log says "Couldn't find Saral's API server"
The bot reads Saral's server address from the website automatically. If that ever fails:
1. In Chrome, log in to Saral, press **F12** → **Network** tab → type `api` in the filter box → click anything in Saral (for example, the dashboard).
2. Click one of the requests. Its URL looks like `https://SOMETHING/api/papertovideo/papers`.
3. Copy the `https://SOMETHING` part into `saral_api_url:` in `config.yaml` and commit.

## ⚠️ YouTube's API audit (affects uploads)
Google keeps videos uploaded by a **new, unaudited** API project **private**, and they can't be made public later. Until your project passes the audit, uploads will land in YouTube Studio as private.
- Apply: **YouTube API Services: Audit and Quota Extension Form**, https://support.google.com/youtube/contact/yt_api_form. It asks for your Google Cloud **project number** and a **privacy-policy link** (a one-page site saying the tool only uploads to your own channel and stores no one else's data). Describe it honestly: *"Personal tool that uploads research-paper explainer videos to my own channel, crediting the paper and authors."* There's no published timeline, and personal-use apps are sometimes declined (there's an appeal form).
- **Optional long-video mode (currently disabled):** set `long_video_upload: "saral_share"` in `config.yaml`. The bot then posts them through **Saral's own "Share to YouTube"** button, which uses Saral's YouTube connection instead of yours. Connect your channel once inside Saral first: open any finished video → **Share → YouTube**. They post publicly as soon as they're ready (no scheduling). Saral's share only supports 16:9 videos, not reels.
- For Shorts while waiting: download them from the run's Artifacts and post them in YouTube Studio.

## Be fair to Saral (and keep the channel healthy)
- Saral is a free, publicly funded project (IIIT Hyderabad / ANRF) that pays for every video it makes. The bot makes **one video at a time** to go easy on their servers. The current configuration requests one Short daily to match the advertised limit. Ask the Saral team about a higher allowance before increasing it.
- YouTube demonetizes channels it sees as *mass-produced or repetitive*. Pin a comment with your own take now and then, and lower `reels_per_day` if retention is low. 2–3 great Shorts beat 6 average ones.

## Changing things
Edit **`config.yaml`** on GitHub: counts per day, publish times, topics to favour, narration language (Hindi, Tamil, Telugu, …), avatar pair, voice, tone. `history.json` records what's been posted, so no paper is used twice.

## If something breaks
Open the failed run in **Actions** and read the log of the *Make and upload* step. Common causes:
- `Saral login failed`: wrong `SARAL_EMAIL` / `SARAL_PASSWORD`, or the step-2 sign-up wasn't done.
- `step ... failed`: Saral had a problem with that paper. The bot skips to a spare paper automatically.
- `invalid_grant` from Google: the YouTube login expired (consent screen left in *Testing*). Redo step 3.5.

## Advanced: run your own copy of Saral
Set `saral_mode: "selfhost"` and add `GEMINI_API_KEY` + `SARVAM_API_KEY` secrets. The workflow then installs Saral's open-source code on the GitHub machine (`scripts/start_saral.sh`) instead of using your account. That costs roughly ₹1,500/month in Sarvam voice credits at 8 videos/day.

## Files
| Path | What it does |
|---|---|
| `bot/discover.py` | Finds and ranks papers |
| `bot/saral.py` | Logs in to Saral and drives it: arXiv import → reel / video → download (+ Saral's YouTube share) |
| `bot/metadata.py` | Titles, descriptions, tags + author credits |
| `bot/youtube.py` | Scheduled uploads (YouTube Data API v3) |
| `bot/main.py` | Runs the whole day (`--dry-run`, `--list-only`) |
| `scripts/get_youtube_token.py` | One-time YouTube login |
| `scripts/start_saral.sh` | Only for `selfhost` mode |
| `.github/workflows/daily.yml` | The daily schedule |
| `tests/` | Offline tests (`pytest`) |
