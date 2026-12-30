# Get Video

Share a Pinterest / Instagram Reel / YouTube Short link and it saves to iPhone Photos.

- `public/index.html` is the paste-a-link page (`index.html` is a copy, keep both the same)
- `api/get.py` runs on Vercel and finds the video (uses yt-dlp)
- `home/server.py` is the optional home helper, needed for YouTube

| | Vercel only | With the home helper |
|---|---|---|
| Pinterest | works | works |
| Instagram | often blocked | falls back to your home connection |
| YouTube Shorts | doesn't work | goes through your home connection |

## 1. Put it on Vercel (one time)

In a terminal, go to the `get-video` folder and run `npx vercel --prod`. Accept the default answers. It prints your web address.

Then, to stop strangers using it: in Vercel, open Project > Settings > Environment Variables, add `ACCESS_KEY` with a long random password, and redeploy. Add `&key=YOURPASSWORD` to the Shortcut address below. The page asks for the key once and remembers it.

## 2. Make the "Get Video" Shortcut (on your iPhone, one time)

1. Open **Shortcuts**, tap **+** and name it **Get Video**.
2. Tap the **(i)**, turn on **Show in Share Sheet**, and set it to receive **URLs** and **Text**.
3. Add these actions in order:
   1. **URL Encode**: encode **Shortcut Input**
   2. **Get Contents of URL**: `https://YOUR-SITE.vercel.app/api/get?url=` then the **URL Encoded Text** variable (then `&key=YOURPASSWORD` if you set one)
   3. **Get Dictionary Value**: get **Value** for `url` in **Contents of URL**
   4. **If** **Dictionary Value** **has any value**
      - **Get Contents of URL**: the **Dictionary Value** from step 3
      - **Save to Photo Album**: **Recents**
   5. **Otherwise**
      - **Get Dictionary Value**: get **Value** for `error` in the **first** Contents of URL
      - **Show Alert**: that **Dictionary Value**
   6. **End If**

The older Shortcut, which uses `redirect=1`, still works. It just can't show you a proper message when something fails.

## 3. Home helper, for YouTube (optional)

Use a computer that's usually on. YouTube blocks data centres like Vercel, but not a normal home connection.

1. Install [Python](https://www.python.org/downloads/) 3.12 or newer, [ffmpeg](https://ffmpeg.org/download.html) and [Tailscale](https://tailscale.com/download). Install Tailscale on your iPhone too, and sign in to the same account on both.
2. In a terminal, in the `get-video` folder:
   ```
   pip install -U "yt-dlp[default,deno]"
   python home/server.py
   ```
   Keep the window open. The first run writes a key to `home/access-key.txt`. Never upload that file.
3. In a second terminal:
   ```
   tailscale serve --bg 8787
   ```
   It prints a private address like `https://my-pc.something.ts.net`. Only your own Tailscale devices can open it. Don't use `tailscale funnel`, which would make it public.
4. In Vercel, set `ACCESS_KEY` to the key from step 2 and `HOME_URL` to the address from step 3, then redeploy.

## If something fails

- **YouTube**: check the computer is awake, the helper window is open, and Tailscale is connected on the phone.
- **Instagram**: private posts won't work. `INSTAGRAM_COOKIES` exists, but it uses a real login and can get that account restricted, so don't use your main account.
- **Everything at once**: the sites changed something. Redeploy on Vercel, and run the `pip install` line again on the home computer, to get the newest yt-dlp.

Only save videos you have the right to save.
