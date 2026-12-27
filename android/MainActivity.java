package local.questg1.launcher;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.ResultReceiver;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.IOException;
import java.io.InputStream;
import java.util.NoSuchElementException;
import java.util.Scanner;

/** Presentation shell for the existing paired relay; transport stays in WirelessService. */
public final class MainActivity extends Activity {
    private static final int BACKGROUND = Color.rgb(249, 250, 246);
    private static final int INK = Color.rgb(33, 38, 29);
    private static final int MUTED = Color.rgb(105, 115, 96);
    private static final int LINE = Color.rgb(225, 230, 218);
    private static final int GREEN = Color.rgb(54, 105, 70);
    private static final int ERROR = Color.rgb(164, 79, 62);
    private String pairing;
    private TextView status;
    private TextView statusTitle;
    private TextView stateBadge;
    private TextView pairingLabel;
    private ProgressBar progress;
    private Button connect;
    private boolean connecting;
    private boolean wide;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(BACKGROUND);
        getWindow().setNavigationBarColor(BACKGROUND);
        getWindow().getDecorView().setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        render();
        try (InputStream input = getAssets().open("pair.txt");
             Scanner scanner = new Scanner(input, "UTF-8")) {
            pairing = scanner.next().trim();
            if (!pairing.matches("[A-Za-z0-9_-]{24,80}")) {
                pairingError("配对信息格式无效，请安装已配对版本。");
            } else {
                pairingLabel.setText("已载入");
                pairingLabel.setTextColor(GREEN);
                showStatus("准备连接", "确认头显网络能够访问机器人，然后点击连接。", "未连接", false, false);
                connect.setEnabled(true);
            }
        } catch (IOException | NoSuchElementException e) {
            pairingError("应用缺少配对信息，请安装已配对版本。");
        }
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private TextView text(String value, int size, int color) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(size);
        view.setTextColor(color);
        view.setTypeface(Typeface.create("sans-serif", Typeface.NORMAL));
        view.setIncludeFontPadding(false);
        view.setLineSpacing(dp(3), 1.05f);
        return view;
    }

    private GradientDrawable surface(int color, int radius, int stroke) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(radius));
        if (stroke != 0) shape.setStroke(dp(1), stroke);
        return shape;
    }

    private LinearLayout column() {
        LinearLayout view = new LinearLayout(this);
        view.setOrientation(LinearLayout.VERTICAL);
        return view;
    }

    private void add(LinearLayout parent, View child, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        params.topMargin = dp(top);
        parent.addView(child, params);
    }

    private void divider(LinearLayout parent, int top) {
        View line = new View(this);
        line.setBackgroundColor(LINE);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(1));
        params.topMargin = dp(top);
        parent.addView(line, params);
    }

    private TextView infoRow(LinearLayout parent, String label, String value, int top) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        TextView name = text(label, 13, MUTED);
        TextView detail = text(value, 14, INK);
        detail.setGravity(Gravity.END);
        row.addView(name, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        row.addView(detail, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT));
        add(parent, row, top);
        return detail;
    }

    private void buttonStyle(Button button) {
        StateListDrawable fills = new StateListDrawable();
        fills.addState(new int[]{-android.R.attr.state_enabled}, surface(Color.rgb(177, 187, 163), 10, 0));
        fills.addState(new int[]{android.R.attr.state_focused}, surface(Color.rgb(237, 245, 224), 10, Color.rgb(141, 171, 117)));
        fills.addState(new int[]{}, surface(Color.rgb(246, 248, 240), 10, 0));
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(Color.rgb(199, 213, 182)), fills, surface(Color.WHITE, 10, 0)));
        button.setBackgroundTintList(null);
        button.setTextColor(new ColorStateList(new int[][]{new int[]{-android.R.attr.state_enabled},new int[]{}},
            new int[]{Color.rgb(81, 94, 65), INK}));
        button.setTextSize(17);
        button.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        button.setAllCaps(false);
        button.setMinHeight(dp(56));
        button.setMinimumHeight(dp(56));
        button.setPadding(dp(20), dp(12), dp(20), dp(12));
        button.setStateListAnimator(null);
        button.setElevation(0);
    }

    private void arrange(LinearLayout grid, LinearLayout hero, LinearLayout info, boolean horizontal) {
        wide = horizontal;
        grid.setOrientation(horizontal ? LinearLayout.HORIZONTAL : LinearLayout.VERTICAL);
        LinearLayout.LayoutParams first = new LinearLayout.LayoutParams(
            horizontal ? 0 : LinearLayout.LayoutParams.MATCH_PARENT,
            horizontal ? LinearLayout.LayoutParams.MATCH_PARENT : LinearLayout.LayoutParams.WRAP_CONTENT,
            horizontal ? 1.2f : 0);
        first.rightMargin = horizontal ? dp(20) : 0;
        first.bottomMargin = horizontal ? 0 : dp(16);
        hero.setLayoutParams(first);
        info.setLayoutParams(new LinearLayout.LayoutParams(
            horizontal ? 0 : LinearLayout.LayoutParams.MATCH_PARENT,
            horizontal ? LinearLayout.LayoutParams.MATCH_PARENT : LinearLayout.LayoutParams.WRAP_CONTENT,
            horizontal ? 1f : 0));
    }

    private void render() {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(BACKGROUND);
        scroll.setOverScrollMode(View.OVER_SCROLL_NEVER);
        LinearLayout content = new LinearLayout(this) {
            @Override protected void onMeasure(int width, int height) {
                int size = MeasureSpec.getSize(width);
                super.onMeasure(MeasureSpec.makeMeasureSpec(Math.min(size, dp(1040)), MeasureSpec.getMode(width)), height);
            }
        };
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(28), dp(28), dp(28), dp(28));
        scroll.addView(content, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
            FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));

        LinearLayout brand = new LinearLayout(this);
        brand.setGravity(Gravity.CENTER_VERTICAL);
        TextView mark = text("Q", 22, Color.WHITE);
        mark.setGravity(Gravity.CENTER);
        mark.setBackground(surface(INK, 9, 0));
        mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        brand.addView(mark, new LinearLayout.LayoutParams(dp(36), dp(36)));
        LinearLayout wordmark = column();
        TextView name = text("Quest / G01", 19, INK);
        name.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        wordmark.addView(name);
        TextView subtitle = text("TELEOP STUDIO", 10, MUTED);
        subtitle.setLetterSpacing(.13f);
        add(wordmark, subtitle, 5);
        LinearLayout.LayoutParams wordmarkParams = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1);
        wordmarkParams.leftMargin = dp(12);
        brand.addView(wordmark, wordmarkParams);
        TextView tag = text("本地连接", 11, MUTED);
        tag.setPadding(dp(12), dp(7), dp(12), dp(7));
        tag.setBackground(surface(Color.WHITE, 20, LINE));
        brand.addView(tag);
        content.addView(brand);

        LinearLayout grid = new LinearLayout(this);
        grid.setBaselineAligned(false);
        LinearLayout hero = column();
        hero.setPadding(dp(28), dp(28), dp(28), dp(28));
        hero.setMinimumHeight(dp(320));
        hero.setBackground(surface(Color.rgb(36, 41, 31), 17, 0));
        TextView eyebrow = text("QUEST  /  G01", 11, Color.rgb(171, 188, 151));
        eyebrow.setLetterSpacing(.12f);
        hero.addView(eyebrow);
        TextView title = text("连接 G01，\n进入工作台。", 32, Color.rgb(249, 251, 244));
        title.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        title.setAccessibilityHeading(true);
        add(hero, title, 24);
        add(hero, text("建立配对连接后，自动打开 Quest Browser。", 14, Color.rgb(189, 202, 172)), 16);
        View spacer = new View(this);
        hero.addView(spacer, new LinearLayout.LayoutParams(1, dp(20), 1));
        connect = new Button(this);
        connect.setText("连接 G01");
        connect.setEnabled(false);
        buttonStyle(connect);
        add(hero, connect, 18);
        connect.setOnClickListener(v -> connect());

        LinearLayout info = column();
        info.setPadding(dp(26), dp(26), dp(26), dp(26));
        info.setBackground(surface(Color.WHITE, 17, LINE));
        LinearLayout heading = new LinearLayout(this);
        heading.setGravity(Gravity.CENTER_VERTICAL);
        TextView infoTitle = text("连接信息", 17, INK);
        infoTitle.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        infoTitle.setAccessibilityHeading(true);
        heading.addView(infoTitle, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        stateBadge = text("待检查", 11, MUTED);
        stateBadge.setPadding(dp(9), dp(5), dp(9), dp(5));
        stateBadge.setBackground(surface(Color.rgb(241, 244, 234), 6, 0));
        heading.addView(stateBadge);
        info.addView(heading);
        add(info, text("机器人地址", 12, MUTED), 26);
        TextView address = text(ReceiverConfig.HOST, 21, INK);
        address.setTypeface(Typeface.MONOSPACE);
        address.setTextIsSelectable(true);
        add(info, address, 8);
        pairingLabel = infoRow(info, "配对信息", "正在读取", 22);
        divider(info, 22);
        LinearLayout stateLine = new LinearLayout(this);
        stateLine.setGravity(Gravity.CENTER_VERTICAL);
        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleSmall);
        progress.setIndeterminateTintList(ColorStateList.valueOf(GREEN));
        progress.setVisibility(View.GONE);
        LinearLayout.LayoutParams progressParams = new LinearLayout.LayoutParams(dp(18), dp(18));
        progressParams.rightMargin = dp(9);
        stateLine.addView(progress, progressParams);
        statusTitle = text("准备连接", 17, INK);
        stateLine.addView(statusTitle);
        add(info, stateLine, 22);
        status = text("正在读取配对信息…", 14, MUTED);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(info, status, 10);
        grid.addView(hero);
        grid.addView(info);
        arrange(grid, hero, info, getResources().getConfiguration().screenWidthDp >= 736);
        grid.addOnLayoutChangeListener((view,left,top,right,bottom,oldLeft,oldTop,oldRight,oldBottom) -> {
            boolean horizontal = right-left >= dp(680) && getResources().getConfiguration().fontScale < 1.4f;
            if (horizontal != wide) arrange(grid, hero, info, horizontal);
        });
        add(content, grid, 24);
        TextView next = text("连接成功后，在浏览器工作台中进入透视遥操、录制数据或管理样本。", 13, MUTED);
        add(content, next, 20);
        setContentView(scroll);
    }

    private void showStatus(String title, String message, String badge, boolean busy, boolean error) {
        statusTitle.setText(title);
        statusTitle.setTextColor(error ? ERROR : INK);
        status.setText(message);
        status.setTextColor(error ? ERROR : MUTED);
        stateBadge.setText(badge);
        stateBadge.setTextColor(error ? ERROR : busy ? GREEN : MUTED);
        stateBadge.setBackground(surface(error ? Color.rgb(255, 241, 235) : busy ? Color.rgb(236, 245, 232) : Color.rgb(241, 244, 234), 6, 0));
        progress.setVisibility(busy ? View.VISIBLE : View.GONE);
    }

    private void pairingError(String message) {
        pairingLabel.setText("不可用");
        pairingLabel.setTextColor(ERROR);
        showStatus("配对信息待修复", message, "配置异常", false, true);
        connect.setEnabled(false);
    }

    private void connect() {
        if (connecting || pairing == null) return;
        connecting = true;
        connect.setEnabled(false);
        connect.setText("正在连接…");
        showStatus("正在连接 G01", "正在建立配对连接，请稍候。", "连接中", true, false);
        ResultReceiver receiver = new ResultReceiver(new Handler(Looper.getMainLooper())) {
            @Override protected void onReceiveResult(int code, Bundle data) {
                if (isFinishing() || isDestroyed()) return;
                if (code == 2) {
                    showStatus("正在准备 G01", data.getString("progress", "正在检查接收服务"), "连接中", true, false);
                    return;
                }
                connecting = false;
                connect.setEnabled(true);
                if (code == 1) {
                    connect.setText("打开工作台");
                    showStatus("G01 已就绪", "正在打开 Quest Browser…", "已连接", true, false);
                    Uri page = Uri.parse("http://127.0.0.1:" + data.getInt("port") + "/")
                        .buildUpon().fragment(pairing).build();
                    openBrowser(page);
                } else {
                    showStatus("连接未完成", data.getString("error", "未连上 G01，请检查网络和接收服务。"), "未连接", false, true);
                    connect.setText("重试连接");
                }
            }
        };
        startForegroundService(new Intent(this, WirelessService.class).putExtra("reply", receiver));
    }

    private void openBrowser(Uri page) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, page).setPackage("com.oculus.browser"));
            finish();
        } catch (ActivityNotFoundException e) {
            showStatus("浏览器暂不可用", "未找到 Quest Browser，请在头显中启用浏览器后重试。", "未打开", false, true);
            connect.setText("重试连接");
        }
    }
}
