# Get Video

Share a Pinterest / Instagram Reel / YouTube Short link and it saves to iPhone Photos.

- `index.html` is the paste-a-link page
- `api/get.py` is the helper that finds the real video address (uses yt-dlp)

## 1. Put it on Vercel (on your Mac, one time)

1. Unzip this folder.
2. Open **Terminal** and type `cd `, then a space, then drag the `get-video` folder into the window. Press Enter.
3. Run:
   ```
   npx vercel --prod
   ```
   Log in when it asks. Accept the default answers by pressing Enter each time.
4. It prints your web address, something like `https://get-video-xxxx.vercel.app`. Open it on your phone to check the page loads.

Optional, to stop strangers using it: in Vercel, go to Project > Settings > Environment Variables, add `ACCESS_KEY` with any password, then redeploy (`npx vercel --prod` again). Then add `&key=YOURPASSWORD` to the Shortcut address below.

## 2. Make the "Get Video" Shortcut (on your iPhone, one time)

1. Open **Shortcuts** and tap **+**. Name it **Get Video**.
2. Tap the **(i)** / settings icon, turn on **Show in Share Sheet**, and set it to receive **URLs** and **Text**.
3. Add these actions in order:
   1. **URL Encode**: encode **Shortcut Input**
   2. **Get Contents of URL**: tap the URL field and type
      `https://YOUR-SITE.vercel.app/api/get?redirect=1&url=`
      then insert the **URL Encoded Text** variable at the end.
   3. **Save to Photo Album**: album **Recents**
   4. (optional) **Show Notification**: "Saved"
4. Tap **Done**.

## 3. Use it

In Pinterest, Instagram or YouTube, tap **Share**, then **Get Video**. The first time, allow access to Photos. The video then lands in your gallery.

## If something fails

- **Pinterest**: should just work.
- **Instagram**: sometimes blocked. Try again later, or add an `INSTAGRAM_COOKIES` environment variable (a cookies.txt exported from a logged-in browser).
- **YouTube Shorts**: usually blocked on Vercel. It needs a small separate server.
- If downloads start failing everywhere, redeploy (`npx vercel --prod`) to pick up the newest yt-dlp.
