package com.uphone.display;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.Display;
import android.view.KeyEvent;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

/**
 * 极简系统级沉浸全屏 USB 有线副屏接收端。
 *
 * - 强制横屏 (sensorLandscape) + 系统级防息屏 (FLAG_KEEP_SCREEN_ON)
 * - 系统级 IMMERSIVE_STICKY 全屏：隐藏顶部状态栏、底部导航栏与挖孔留边
 * - singleTask 单实例模式：电脑端每次点击「一键在平板打开」直接复用同一全屏窗口，不堆标签页
 * - 仅允许加载本机 USB 隧道 (127.0.0.1 / localhost) 的 /tablet 页面，内置 Chromium 硬件 WebCodecs 解码
 */
public class MainActivity extends Activity {

    private static final String PREFS_NAME = "uphone_display_prefs";
    private static final String KEY_LAST_URL = "last_url";
    private static final long BACK_EXIT_WINDOW_MS = 2000L;
    private static final long REBUILD_WINDOW_MS = 60_000L;
    private static final int MAX_REBUILDS_PER_WINDOW = 3;

    private FrameLayout rootLayout;
    private WebView webView;
    private String currentUrl = "";
    private String pendingLoadUrl = null;
    private boolean pendingShowWaiting = false;
    private boolean pendingRebuild = false;
    private boolean isActivityResumed = false;
    private long rebuildWindowStartMs = 0L;
    private int rebuildCountInWindow = 0;
    private float targetRefreshHz = 120.0f;
    private long lastBackPressAt = 0L;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        }

        Window window = getWindow();
        window.addFlags(
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                        | WindowManager.LayoutParams.FLAG_FULLSCREEN
                        | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS
        );
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            WindowManager.LayoutParams lp = window.getAttributes();
            lp.layoutInDisplayCutoutMode =
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            window.setAttributes(lp);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false);
        }
        applyHighRefreshRate();

        rootLayout = new FrameLayout(this);
        rootLayout.setBackgroundColor(Color.BLACK);
        setContentView(rootLayout);
        enterImmersiveMode();

        // 延迟到 onResume（确认前台 isTop=true）再创建 WebView，
        // 避免息屏/后台拉起时创建 WebView 触发厂商自启拦截 SandboxedProcessService
        handleIncomingIntent(getIntent(), true);
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void createAndAttachWebView() {
        if (webView != null) {
            try {
                rootLayout.removeView(webView);
                webView.stopLoading();
                webView.destroy();
            } catch (Throwable ignored) {
                // 忽略旧实例清理异常
            }
            webView = null;
        }

        WebView next = new WebView(this);
        next.setBackgroundColor(Color.BLACK);
        next.setOverScrollMode(View.OVER_SCROLL_NEVER);
        next.setVerticalScrollBarEnabled(false);
        next.setHorizontalScrollBarEnabled(false);
        next.setScrollBarStyle(View.SCROLLBARS_INSIDE_OVERLAY);
        next.setHapticFeedbackEnabled(false);

        WebSettings settings = next.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);

        next.setWebChromeClient(new WebChromeClient());
        next.addJavascriptInterface(new UphoneNativeBridge(), "UphoneNative");
        next.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request != null ? request.getUrl() : null;
                if (uri != null && isAllowedLocalUrl(uri.toString())) {
                    return false;
                }
                return true;
            }

            @Override
            public void onReceivedError(
                    WebView view,
                    WebResourceRequest request,
                    WebResourceError error
            ) {
                if (request != null && request.isForMainFrame()) {
                    String desc = (error != null && error.getDescription() != null)
                            ? error.getDescription().toString()
                            : "连接失败";
                    showWaitingPage("无法连接到电脑副屏服务（" + desc + "）", currentUrl);
                }
            }

            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                // 联想 ZUI 等系统在息屏/后台拦截或回收 WebView 渲染子进程时：
                // 后台状态下不立即新建进程（防止循环被杀耗电），延后到 onResume() 前台重建并限流退避
                final String reloadUrl = currentUrl;
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed()) {
                        return;
                    }
                    if (webView != null) {
                        rootLayout.removeView(webView);
                        webView.destroy();
                        webView = null;
                    }
                    if (!isActivityResumed) {
                        pendingRebuild = true;
                        if (isAllowedLocalUrl(reloadUrl)) {
                            pendingLoadUrl = reloadUrl;
                        } else {
                            pendingShowWaiting = true;
                        }
                        return;
                    }
                    long now = SystemClock.uptimeMillis();
                    if (rebuildWindowStartMs == 0L || now - rebuildWindowStartMs > REBUILD_WINDOW_MS) {
                        rebuildWindowStartMs = now;
                        rebuildCountInWindow = 0;
                    }
                    rebuildCountInWindow += 1;
                    createAndAttachWebView();
                    if (rebuildCountInWindow > MAX_REBUILDS_PER_WINDOW) {
                        showWaitingPage("渲染进程连续异常重启，请关闭应用后重新从电脑端拉起", "");
                        return;
                    }
                    if (isAllowedLocalUrl(reloadUrl)) {
                        webView.onResume();
                        webView.loadUrl(reloadUrl);
                    } else {
                        showWaitingPage("等待电脑端启动有线副屏", "");
                    }
                });
                return true;
            }
        });

        rootLayout.addView(
                next,
                new FrameLayout.LayoutParams(
                        FrameLayout.LayoutParams.MATCH_PARENT,
                        FrameLayout.LayoutParams.MATCH_PARENT
                )
        );
        webView = next;
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        enterImmersiveMode();
        handleIncomingIntent(intent, false);
    }

    @Override
    protected void onResume() {
        super.onResume();
        isActivityResumed = true;
        applyHighRefreshRate();
        enterImmersiveMode();
        if (webView == null || pendingRebuild) {
            pendingRebuild = false;
            createAndAttachWebView();
        }
        if (webView != null) {
            webView.onResume();
            if (pendingLoadUrl != null) {
                String urlToLoad = pendingLoadUrl;
                pendingLoadUrl = null;
                pendingShowWaiting = false;
                webView.stopLoading();
                webView.loadUrl(urlToLoad);
            } else if (pendingShowWaiting) {
                pendingShowWaiting = false;
                showWaitingPage("等待电脑端启动有线副屏", "");
            }
        }
    }

    @Override
    protected void onPause() {
        isActivityResumed = false;
        if (webView != null) {
            webView.onPause();
        }
        super.onPause();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            enterImmersiveMode();
        }
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            long now = SystemClock.uptimeMillis();
            if (now - lastBackPressAt < BACK_EXIT_WINDOW_MS) {
                finish();
            } else {
                lastBackPressAt = now;
                Toast.makeText(this, "再按一次返回键退出 USB 副屏", Toast.LENGTH_SHORT).show();
            }
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.loadUrl("about:blank");
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private void handleIncomingIntent(Intent intent, boolean allowSavedFallback) {
        String incoming = extractUrl(intent);
        if (incoming != null) {
            loadDisplayUrl(incoming);
            return;
        }
        if (allowSavedFallback) {
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
            String saved = prefs.getString(KEY_LAST_URL, "");
            if (isAllowedLocalUrl(saved)) {
                loadDisplayUrl(saved);
                return;
            }
            if (!isActivityResumed || webView == null) {
                pendingShowWaiting = true;
            } else {
                showWaitingPage("等待电脑端启动有线副屏", "");
            }
        }
    }

    private String extractUrl(Intent intent) {
        if (intent == null) {
            return null;
        }
        Uri data = intent.getData();
        String raw = data != null ? data.toString() : intent.getStringExtra("url");
        if (!isAllowedLocalUrl(raw)) {
            return null;
        }
        return appendAppFlag(raw);
    }

    private boolean isAllowedLocalUrl(String url) {
        if (url == null) {
            return false;
        }
        String trimmed = url.trim();
        if (trimmed.isEmpty()) {
            return false;
        }
        Uri uri;
        try {
            uri = Uri.parse(trimmed);
        } catch (Exception ignored) {
            return false;
        }
        if (uri == null) {
            return false;
        }
        String scheme = uri.getScheme();
        if (!"http".equalsIgnoreCase(scheme) && !"https".equalsIgnoreCase(scheme)) {
            return false;
        }
        // 拒绝 userinfo（如 http://localhost:80@evil.com 绕过）
        if (uri.getUserInfo() != null && !uri.getUserInfo().isEmpty()) {
            return false;
        }
        String host = uri.getHost();
        if (host == null) {
            return false;
        }
        if (!"127.0.0.1".equalsIgnoreCase(host) && !"localhost".equalsIgnoreCase(host)) {
            return false;
        }
        return uri.getPort() > 0;
    }

    private String appendAppFlag(String raw) {
        String trimmed = raw.trim();
        if (trimmed.contains("app=1")) {
            return trimmed;
        }
        return trimmed + (trimmed.contains("?") ? "&app=1" : "?app=1");
    }

    private void loadDisplayUrl(String url) {
        currentUrl = url;
        targetRefreshHz = parseTargetRefreshHz(url, targetRefreshHz);
        applyHighRefreshRate();
        getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                .edit()
                .putString(KEY_LAST_URL, url)
                .apply();
        // 若 Activity 尚未进入前台（例如息屏/锁屏时收到 am start），暂存 URL 等 onResume 再加载，
        // 避免在后台初始化 WebView 渲染进程被厂商自启拦截导致永久黑屏。
        if (!isActivityResumed || webView == null) {
            pendingLoadUrl = url;
            return;
        }
        pendingLoadUrl = null;
        webView.onResume();
        webView.stopLoading();
        webView.loadUrl(url);
    }

    private static float parseTargetRefreshHz(String url, float fallback) {
        if (url == null || url.isEmpty()) {
            return fallback;
        }
        try {
            String raw = Uri.parse(url).getQueryParameter("fps");
            if (raw != null && !raw.trim().isEmpty()) {
                float parsed = Float.parseFloat(raw.trim());
                if (parsed >= 30.0f && parsed <= 240.0f) {
                    return parsed;
                }
            }
        } catch (Throwable ignored) {
            // 忽略非法 fps 参数
        }
        return fallback;
    }

    private void showWaitingPage(String statusText, String retryUrl) {
        String safeStatus = escapeHtml(statusText);
        String safeRetry = escapeHtml(retryUrl);
        String retryBlock = retryUrl != null && !retryUrl.isEmpty()
                ? "<p class='url'>" + safeRetry + "</p>"
                + "<button onclick=\"location.href='" + safeRetry + "'\">重试连接</button>"
                : "";
        String html = "<!doctype html><html><head><meta charset='utf-8'>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no'>"
                + "<style>"
                + "html,body{margin:0;height:100%;background:#111214;color:#f5f5f7;"
                + "font-family:-apple-system,BlinkMacSystemFont,sans-serif;"
                + "display:flex;align-items:center;justify-content:center;text-align:center;user-select:none;}"
                + ".card{max-width:460px;padding:34px 32px;border-radius:24px;background:#1c1c1e;"
                + "border:1px solid rgba(255,255,255,0.1);box-shadow:0 24px 64px rgba(0,0,0,0.6);}"
                + "h1{margin:0 0 10px;font-size:20px;font-weight:600;letter-spacing:-0.015em;color:#f5f5f7;}"
                + "p{margin:8px 0;font-size:13px;line-height:1.65;color:#a1a1a6;}"
                + ".status{color:#409cff;font-weight:600;}"
                + ".url{font-family:monospace;font-size:11px;word-break:break-all;color:#8e8e93;margin-top:12px;}"
                + "button{margin-top:18px;padding:10px 24px;border-radius:12px;border:none;"
                + "background:#0a84ff;color:#ffffff;font-size:13px;font-weight:600;}"
                + "</style></head><body><div class='card'>"
                + "<h1>USB 有线扩展副屏</h1>"
                + "<p class='status'>" + safeStatus + "</p>"
                + "<p>请在电脑端打开「USB 手机监控台 → 有线副屏」，点击「启动有线副屏」即可自动连接。</p>"
                + retryBlock
                + "</div></body></html>";
        webView.loadDataWithBaseURL("http://127.0.0.1/", html, "text/html", "utf-8", null);
    }

    private static String escapeHtml(String s) {
        if (s == null) {
            return "";
        }
        return s.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\"", "&quot;")
                .replace("'", "&#39;");
    }

    @SuppressWarnings("deprecation")
    private void applyHighRefreshRate() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            return;
        }
        try {
            Display display = null;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                display = getDisplay();
            }
            if (display == null) {
                WindowManager wm = getWindowManager();
                if (wm != null) {
                    display = wm.getDefaultDisplay();
                }
            }
            if (display == null) {
                return;
            }
            Display.Mode current = display.getMode();
            Display.Mode[] modes = display.getSupportedModes();
            if (current == null || modes == null || modes.length == 0) {
                return;
            }

            // 按电脑端目标帧率智能匹配平板硬件刷新率：
            // - 144 FPS -> 144Hz（精确同步）；120/60 FPS -> 120Hz（整除无抖动）；90 FPS -> 90Hz；
            // - 若硬件无精确档位，优先选择 >= 目标帧率的最低整除/邻近档位，否则选最高刷新率。
            float desiredHz = targetRefreshHz;
            if (desiredHz <= 61.0f) {
                desiredHz = 120.0f;
            }
            Display.Mode exactMatch = null;
            Display.Mode bestAtOrAbove = null;
            Display.Mode highest = current;
            for (Display.Mode mode : modes) {
                if (mode.getPhysicalWidth() != current.getPhysicalWidth()
                        || mode.getPhysicalHeight() != current.getPhysicalHeight()) {
                    continue;
                }
                float hz = mode.getRefreshRate();
                if (Math.abs(hz - desiredHz) <= 1.5f) {
                    exactMatch = mode;
                }
                if (hz + 0.5f >= desiredHz) {
                    if (bestAtOrAbove == null || hz < bestAtOrAbove.getRefreshRate()) {
                        bestAtOrAbove = mode;
                    }
                }
                if (hz > highest.getRefreshRate()) {
                    highest = mode;
                }
            }
            Display.Mode chosen = exactMatch != null
                    ? exactMatch
                    : (bestAtOrAbove != null ? bestAtOrAbove : highest);
            Window window = getWindow();
            WindowManager.LayoutParams lp = window.getAttributes();
            if (lp.preferredDisplayModeId != chosen.getModeId()
                    || Math.abs(lp.preferredRefreshRate - chosen.getRefreshRate()) > 0.5f) {
                lp.preferredDisplayModeId = chosen.getModeId();
                lp.preferredRefreshRate = chosen.getRefreshRate();
                window.setAttributes(lp);
            }
        } catch (Throwable ignored) {
            // 忽略特殊系统限制
        }
    }

    private final class UphoneNativeBridge {
        @JavascriptInterface
        public void setBrightness(final float level) {
            if (!isAllowedLocalUrl(currentUrl)) {
                return;
            }
            runOnUiThread(() -> {
                try {
                    Window window = getWindow();
                    WindowManager.LayoutParams lp = window.getAttributes();
                    if (level < 0.0f) {
                        lp.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE;
                    } else {
                        lp.screenBrightness = Math.max(0.05f, Math.min(1.0f, level));
                    }
                    window.setAttributes(lp);
                } catch (Throwable ignored) {
                    // 忽略特殊机型窗口属性限制
                }
            });
        }

        @JavascriptInterface
        public float getBrightness() {
            if (!isAllowedLocalUrl(currentUrl)) {
                return -1.0f;
            }
            try {
                return getWindow().getAttributes().screenBrightness;
            } catch (Throwable ignored) {
                return -1.0f;
            }
        }

        @JavascriptInterface
        public void exitApp() {
            if (!isAllowedLocalUrl(currentUrl)) {
                return;
            }
            runOnUiThread(() -> finish());
        }
    }

    @SuppressWarnings("deprecation")
    private void enterImmersiveMode() {
        View decor = getWindow().getDecorView();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                controller.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                controller.setSystemBarsBehavior(
                        WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                );
            }
        } else {
            int flags = View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                    | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    | View.SYSTEM_UI_FLAG_FULLSCREEN;
            decor.setSystemUiVisibility(flags);
        }
    }
}
