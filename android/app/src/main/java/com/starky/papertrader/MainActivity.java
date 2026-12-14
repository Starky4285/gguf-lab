package com.starky.papertrader;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Paper Trader: a small WebView shell around the web app in docs/.
 *
 * Pages and data are read from the paper-trader branch on GitHub (raw.githubusercontent.com), so the app
 * updates itself without a new APK. Every file is cached on the phone; when there is no connection the
 * cached copy is used, and the copy bundled inside the APK is the last fallback for the app's own files.
 */
public class MainActivity extends Activity {
    static final int SHELL_VERSION = 1;
    static final String HOST = "appassets.androidplatform.net";
    static final String START = "https://" + HOST + "/app/index.html";
    static final String REMOTE = "https://raw.githubusercontent.com/Starky4285/gguf-lab/paper-trader/docs/";

    private WebView web;
    private final ExecutorService background = Executors.newSingleThreadExecutor();

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        web.setFitsSystemWindows(true);
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setUserAgentString(s.getUserAgentString() + " PaperTraderApp/" + SHELL_VERSION);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (!HOST.equals(u.getHost())) {
                    return null;                                  // GitHub API calls etc. go out normally
                }
                String path = u.getPath() == null ? "" : u.getPath();
                if (!path.startsWith("/app/")) {
                    return status(404, "Not Found");
                }
                String rel = path.substring(5);
                if (rel.isEmpty()) {
                    rel = "index.html";
                }
                if (rel.contains("..")) {
                    return status(404, "Not Found");
                }
                boolean fresh = rel.startsWith("data/") || rel.endsWith(".json");
                return fresh ? networkFirst(rel) : cacheFirst(rel);
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (HOST.equals(u.getHost())) {
                    return false;
                }
                openOutside(u);                                   // news, GitHub, the Word report
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient());            // shows confirm() dialogs
        web.setDownloadListener((url, userAgent, disposition, mime, length) -> openOutside(Uri.parse(url)));

        if (state == null || web.restoreState(state) == null) {
            web.loadUrl(START);
        }
    }

    // ---------------------------------------------------------------------------------- serving files

    /** Data: newest copy from GitHub; the cached copy when offline. */
    private WebResourceResponse networkFirst(String rel) {
        File cached = cacheFile(rel);
        Got g = download(REMOTE + rel, 10000);
        if (g.code == 200) {
            save(cached, g.body);
            return ok(rel, g.body);
        }
        if (g.code == 404) {
            return status(404, "Not Found");
        }
        if (cached.exists()) {
            return ok(rel, read(cached));
        }
        return status(503, "Offline");
    }

    /** App files: the cached copy at once (refreshed in the background for next time). */
    private WebResourceResponse cacheFirst(String rel) {
        File cached = cacheFile(rel);
        if (cached.exists()) {
            background.execute(() -> {
                Got g = download(REMOTE + rel, 15000);
                if (g.code == 200) {
                    save(cached, g.body);
                }
            });
            return ok(rel, read(cached));
        }
        Got g = download(REMOTE + rel, 8000);
        if (g.code == 200) {
            save(cached, g.body);
            return ok(rel, g.body);
        }
        try {
            return ok(rel, readAll(getAssets().open("www/" + rel)));
        } catch (IOException e) {
            return status(404, "Not Found");
        }
    }

    private File cacheFile(String rel) {
        return new File(getFilesDir(), "web/" + rel);
    }

    private static final class Got {
        final int code;
        final byte[] body;

        Got(int code, byte[] body) {
            this.code = code;
            this.body = body;
        }
    }

    private static Got download(String url, int timeoutMs) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(timeoutMs);
            c.setReadTimeout(timeoutMs);
            c.setUseCaches(false);
            c.setRequestProperty("Cache-Control", "no-cache");
            int code = c.getResponseCode();
            if (code != 200) {
                return new Got(code, null);
            }
            try (InputStream in = c.getInputStream()) {
                return new Got(200, readAll(in));
            }
        } catch (IOException e) {
            return new Got(0, null);
        } finally {
            if (c != null) {
                c.disconnect();
            }
        }
    }

    private static WebResourceResponse ok(String rel, byte[] body) {
        Map<String, String> headers = new HashMap<>();
        headers.put("Cache-Control", "no-store");
        String mime = mimeOf(rel);
        String encoding = mime.startsWith("text/") || mime.contains("json") || mime.contains("javascript") ? "utf-8" : null;
        return new WebResourceResponse(mime, encoding, 200, "OK", headers, new ByteArrayInputStream(body));
    }

    private static WebResourceResponse status(int code, String reason) {
        return new WebResourceResponse("text/plain", "utf-8", code, reason, new HashMap<>(),
                new ByteArrayInputStream(new byte[0]));
    }

    private static String mimeOf(String rel) {
        String r = rel.toLowerCase(Locale.ROOT);
        if (r.endsWith(".html")) return "text/html";
        if (r.endsWith(".js")) return "application/javascript";
        if (r.endsWith(".css")) return "text/css";
        if (r.endsWith(".json")) return "application/json";
        if (r.endsWith(".webmanifest")) return "application/manifest+json";
        if (r.endsWith(".png")) return "image/png";
        if (r.endsWith(".svg")) return "image/svg+xml";
        if (r.endsWith(".docx")) return "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
        return "application/octet-stream";
    }

    private static byte[] readAll(InputStream in) throws IOException {
        try (InputStream src = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[16384];
            int n;
            while ((n = src.read(buf)) != -1) {
                out.write(buf, 0, n);
            }
            return out.toByteArray();
        }
    }

    private static byte[] read(File f) {
        try {
            return readAll(new FileInputStream(f));
        } catch (IOException e) {
            return new byte[0];
        }
    }

    private static void save(File f, byte[] body) {
        File dir = f.getParentFile();
        if (dir != null && !dir.isDirectory() && !dir.mkdirs()) {
            return;
        }
        File tmp = new File(f.getPath() + "." + Thread.currentThread().getId() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(body);
        } catch (IOException e) {
            tmp.delete();
            return;
        }
        if (!tmp.renameTo(f)) {
            tmp.delete();
        }
    }

    // ---------------------------------------------------------------------------------- activity plumbing

    private void openOutside(Uri u) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, u));
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "No app can open this link", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onPause() {
        web.onPause();                                            // the page stops refreshing in the background
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        if (web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        background.shutdownNow();
        web.destroy();
        super.onDestroy();
    }
}
