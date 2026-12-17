package com.sajid.downloader;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.view.KeyEvent;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.Toast;

import java.net.URLDecoder;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Personal Downloader — WebView অ্যাপ (SAJID AHMED)
 *
 * কাজ: সার্ভারের ওয়েবসাইট চালায়, ভিডিও ডাউনলোড বাটন চাপলে
 * DownloadManager দিয়ে সরাসরি ফোনের Downloads ফোল্ডারে সেভ করে।
 * সার্ভার ঠিকানা প্রথমবার/এরর হলে ইউজার নিজে বসাতে পারে (সেভ থাকে)।
 */
public class MainActivity extends Activity implements SensorEventListener {

    private static final String PREFS = "pd_prefs";
    private static final String KEY_URL = "server_url";
    private static final String DEFAULT_URL = "https://dwonload-ai.onrender.com";
    private static final int PERM_STORAGE = 1001;

    private WebView web;
    private ProgressBar progress;
    private String serverUrl;

    // জাইরো — ফোন নাড়ালে ওয়েবসাইটের কার্ডও নাড়ানোর জন্য (JS-এ __gyro ব্রিজ)
    private SensorManager sensorManager;
    private Sensor accelSensor;
    private float gx, gy, gz;
    private long lastGyroPush;

    // স্টোরেজ পারমিশন অপেক্ষায় থাকা ডাউনলোড
    private String pendUrl, pendUa, pendDisp, pendMime;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        serverUrl = sp.getString(KEY_URL, DEFAULT_URL);

        // লেআউট কোডেই — কোনো XML ছাড়া (কম ফাইল, কম ঝামেলা)
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF000000);

        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        progress.setVisibility(View.GONE);
        root.addView(progress, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                (int) (3 * getResources().getDisplayMetrics().density)));

        web = new WebView(this);
        root.addView(web, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        setContentView(root);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);       // localStorage — হিস্টরি/পছন্দ/থিম সেভ থাকে
        s.setDatabaseEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        CookieManager.getInstance().setAcceptCookie(true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                String u = req.getUrl().toString();
                // নিজের সার্ভার ছাড়া অন্য লিঙ্ক সিস্টেম ব্রাউজারে খোলবে
                if (!isSameHost(u)) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(u))); }
                    catch (Exception ignored) {}
                    return true;
                }
                return false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) {
                    progress.setVisibility(View.GONE);
                    showUrlDialog("সার্ভারে পৌঁছানো গেল না। সঠিক URL দিয়ে লোড করুন।");
                }
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int p) {
                progress.setVisibility(p < 100 ? View.VISIBLE : View.GONE);
                progress.setProgress(p);
            }
        });

        // ওয়েবসাইটের DOWNLOAD বাটন এখানে ধরা পড়ে → সরাসরি ফোনে সেভ
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition,
                                        String mimeType, long contentLength) {
                downloadFile(url, userAgent, contentDisposition, mimeType);
            }
        });

        if (savedInstanceState != null) web.restoreState(savedInstanceState);
        else web.loadUrl(serverUrl);
    }

    private boolean isSameHost(String u) {
        try {
            Uri a = Uri.parse(serverUrl);
            Uri b = Uri.parse(u);
            String ha = a.getHost(), hb = b.getHost();
            return ha != null && ha.equalsIgnoreCase(hb);
        } catch (Exception e) {
            return true;
        }
    }

    /** সার্ভার URL বদলানোর ডায়ালগ (এরর হলে নিজে থেকে খোলে) */
    private void showUrlDialog(String message) {
        if (isFinishing()) return;
        final EditText input = new EditText(this);
        input.setText(serverUrl);
        input.setSingleLine(true);
        input.setHint("https://example.com");
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        LinearLayout wrap = new LinearLayout(this);
        wrap.setPadding(pad, pad / 2, pad, 0);
        wrap.addView(input, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        new AlertDialog.Builder(this)
                .setTitle("সার্ভার URL")
                .setMessage(message)
                .setView(wrap)
                .setCancelable(true)
                .setPositiveButton("সেভ ও লোড", (d, w) -> {
                    String u = input.getText().toString().trim();
                    if (u.isEmpty()) return;
                    if (!u.startsWith("http://") && !u.startsWith("https://")) u = "https://" + u;
                    serverUrl = u;
                    getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, u).apply();
                    web.loadUrl(u);
                })
                .setNegativeButton("বাতিল", null)
                .show();
    }

    private void downloadFile(String url, String ua, String disp, String mime) {
        String m = (mime == null || mime.isEmpty()) ? "application/octet-stream" : mime;
        // Android 9 পর্যন্ত: Downloads ফোল্ডারে সেভ করতে রানটাইম পারমিশন লাগে
        if (Build.VERSION.SDK_INT <= 28
                && checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            pendUrl = url; pendUa = ua; pendDisp = disp; pendMime = m;
            requestPermissions(new String[]{android.Manifest.permission.WRITE_EXTERNAL_STORAGE}, PERM_STORAGE);
            return;
        }
        enqueue(url, ua, disp, m);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (code == PERM_STORAGE && pendUrl != null) {
            if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
                enqueue(pendUrl, pendUa, pendDisp, pendMime);
            } else {
                Toast.makeText(this, "অনুমতি ছাড়া ডাউনলোড হবে না", Toast.LENGTH_LONG).show();
            }
            pendUrl = null;
        }
    }

    private void enqueue(String url, String ua, String disp, String mime) {
        try {
            DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
            if (ua != null && !ua.isEmpty()) req.addRequestHeader("User-Agent", ua);
            req.setMimeType(mime);
            String name = guessName(url, disp);
            req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            req.setAllowedOverMetered(true);
            req.setAllowedOverRoaming(true);
            DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            if (dm != null) {
                dm.enqueue(req);
                Toast.makeText(this, "ডাউনলোড শুরু: " + name, Toast.LENGTH_SHORT).show();
                return;
            }
        } catch (Exception ignored) { }
        // ব্যর্থ হলে সিস্টেম ব্রাউজারে খুলে দিই
        try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))); }
        catch (Exception e) { Toast.makeText(this, "ডাউনলোড করা যায়নি", Toast.LENGTH_SHORT).show(); }
    }

    /** ফাইলনেম: Content-Disposition → না হলে URL-এর n= প্যারামিটার → ডিফল্ট */
    private String guessName(String url, String disp) {
        if (disp != null) {
            Matcher m = Pattern.compile(
                    "filename\\*?=[^']*'[^']*'?([^;]+)|filename=\"?([^\"]+)\"?|filename=([^;\"]+)")
                    .matcher(disp);
            if (m.find()) {
                String g = m.group(1) != null ? m.group(1) : (m.group(2) != null ? m.group(2) : m.group(3));
                if (g != null) {
                    try { g = URLDecoder.decode(g.trim(), "UTF-8"); } catch (Exception ignored) { }
                    g = g.replace("\"", "").trim();
                    if (!g.isEmpty()) return g;
                }
            }
        }
        try {
            String n = Uri.parse(url).getQueryParameter("n");
            if (n != null && !n.isEmpty()) {
                try { n = URLDecoder.decode(n, "UTF-8"); } catch (Exception ignored) { }
                return n;
            }
        } catch (Exception ignored) { }
        return URLUtil.guessFileName(url, disp, "application/octet-stream");
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && web != null && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (web != null) web.saveState(outState);
    }

    @Override
    protected void onPause() {
        if (sensorManager != null) sensorManager.unregisterListener(this);
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        // অ্যাকসেলারোমিটার চালু — ফোন নাড়ালে JS-এ ঝোঁক পাঠানো হয়
        sensorManager = (SensorManager) getSystemService(SENSOR_SERVICE);
        accelSensor = sensorManager != null
                ? sensorManager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) : null;
        if (accelSensor != null) {
            sensorManager.registerListener(this, accelSensor, SensorManager.SENSOR_DELAY_GAME);
        }
    }

    /** ফোনের ঝোঁক → window.__gyro(beta, gamma) — পেজের কার্ড ঘুরে ওঠে */
    @Override
    public void onSensorChanged(SensorEvent event) {
        if (event.sensor.getType() != Sensor.TYPE_ACCELEROMETER || web == null) return;
        float a = 0.12f; // হাতের কাঁপা কমানোর স্মুথ ফিল্টার
        gx += a * (event.values[0] - gx);
        gy += a * (event.values[1] - gy);
        gz += a * (event.values[2] - gz);
        long now = System.currentTimeMillis();
        if (now - lastGyroPush < 50) return; // সেকেন্ডে ২০ বার — CPU বাঁচে, ল্যাগ হয় না
        lastGyroPush = now;
        final double beta = Math.toDegrees(Math.atan2(-gy, Math.sqrt(gx * gx + gz * gz)));
        final double gamma = Math.toDegrees(Math.atan2(gx, Math.sqrt(gy * gy + gz * gz)));
        runOnUiThread(() -> {
            try {
                if (web != null) {
                    web.evaluateJavascript(
                            "window.__gyro&&window.__gyro(" + beta + "," + gamma + ")", null);
                }
            } catch (Exception ignored) { }
        });
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) { }

    @Override
    protected void onDestroy() {
        if (web != null) { web.destroy(); web = null; }
        super.onDestroy();
    }
}
