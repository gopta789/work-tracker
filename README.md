# Daily Work Tracker

A chat web app. You type what you worked on, Gemini understands it, and the app updates
`Daily Work Tracker.xlsx` in your Google Drive. It works in any browser, including on a phone.

Columns: Date, Work Allotted, Work Done, Blockers, Priority of Work, Notes, Description,
Personal Development. Each piece of work gets its own row, so one day can have several rows.

## Put it online with GitHub and Vercel

You need free GitHub, Vercel and Google accounts.

### 1. Get the keys

**Gemini:** create an API key at https://aistudio.google.com/apikey. There is a free tier; see Privacy
below for what Google may do with free-tier messages.

**Google:**

1. Open https://console.cloud.google.com and create a project.
2. Search for **Google Drive API** and click **Enable**.
3. Open **Google Auth Platform**, click **Get started**, enter an app name and your email, and
   choose **External**.
4. Under **Audience**, click **Publish app**. If you leave it in "Testing", Google signs you out
   every 7 days.
5. Under **Clients**, create a client of type **Web application**. Under **Authorized redirect
   URIs**, add `http://localhost:8321/auth/callback`.
6. Copy the client ID and client secret.

### 2. Check them

In PowerShell, in this folder:

    python -m venv "$env:LOCALAPPDATA\tracker-venv"
    & "$env:LOCALAPPDATA\tracker-venv\Scripts\python.exe" -m pip install -r requirements.txt
    & "$env:LOCALAPPDATA\tracker-venv\Scripts\python.exe" check_setup.py

It asks for the keys without saving them, sends Gemini one tiny message, opens
Google sign-in, and creates and deletes a test file on your Drive. Both results should say OK.

### 3. Upload to GitHub

Put the contents of this folder in a new **private** repository, with `app.py` at its top level. Never
put keys in a file here.

### 4. Import into Vercel

1. In Vercel, choose **Add New > Project**, pick the repository and click **Deploy**.
2. Note the address it gives, such as `https://my-tracker.vercel.app`. It shows "Setup is not
   finished" for now.
3. In the Google client from step 1, add a second redirect URI: that address followed by
   `/auth/callback`, for example `https://my-tracker.vercel.app/auth/callback`.
4. In Vercel, open **Settings > Environment Variables** and add these for **Production**:

| Name | Value |
|---|---|
| `GEMINI_API_KEY` | From step 1 |
| `GOOGLE_CLIENT_ID` | From step 1 |
| `GOOGLE_CLIENT_SECRET` | From step 1 |
| `ALLOWED_EMAILS` | Your Google email. Separate several with commas; each person gets their own file. |
| `SESSION_SECRET` | Long random text. To make one: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `PUBLIC_URL` | Your address, such as `https://my-tracker.vercel.app` |

5. Open **Deployments**, and choose **Redeploy** from the menu of the latest one. New settings only
   apply after this.

Open your address and sign in with Google. The app creates the Excel file in My Drive. Later changes
pushed to GitHub go live by themselves.

## Use

- "Today I was given the sales report and the login bug. Report is done, bug is high priority."
- "Login bug is fixed now."
- "Yesterday I spent an hour on a Python course."
- "Summarise this week, with blockers."

You can also edit the file by hand. Keep the column names in row 1 as they are. Charts or pictures
added to the file are lost the next time the app saves. Google Drive keeps earlier versions of the
file: right-click it and choose **File information > Manage versions**.

## Privacy

- The app can open only the files it created in your Drive.
- The server stores nothing. Your Google sign-in (30 days) and the current chat are encrypted and
  kept in your browser. Changing `SESSION_SECRET` signs everyone out.
- Chat messages and the rows Gemini reads go to Google's Gemini API. On the free tier, Google may use
  them to improve its products; on the paid tier it does not. For confidential work, turn on billing
  for the key's project. The model is set in `assistant.py`.

## Run it on your own PC

    & "$env:LOCALAPPDATA\tracker-venv\Scripts\python.exe" app.py

Then open http://localhost:8321. (Step 2 above creates `tracker-venv`.) It starts without any keys:

- Until Google is set up, entries go to `Daily Work Tracker.xlsx` in this folder, with no sign-in.
- Until Gemini is set up, the page works but the chat can't answer.

To connect them, set the values in the same window and start the app again:

    $env:GEMINI_API_KEY = "your-key"
    $env:GOOGLE_CLIENT_ID = "..."
    $env:GOOGLE_CLIENT_SECRET = "..."
    $env:ALLOWED_EMAILS = "you@gmail.com"

Entries in the local file are not copied to Drive. To run the tests, install `pytest httpx` and run
`python -m pytest`.

| File | Purpose |
|---|---|
| `app.py` | Entry point and settings |
| `web.py` | Pages and API |
| `auth.py` | Google sign-in, encryption |
| `assistant.py` | Gemini: instructions, tools, model |
| `tracker.py` | Excel: columns, add, update, delete |
| `storage.py` | Google Drive or local file |
| `static/index.html` | The page |
| `check_setup.py` | Checks the Gemini and Google keys |
| `test_tracker.py` | Automated tests, no keys needed |
