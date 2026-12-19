package io.github.minhhoang2007.vivi;

import android.Manifest;
import android.animation.LayoutTransition;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.media.PlaybackParams;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Method;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Locale;

public class MainActivity extends Activity {
    static final String SERVER = "http://127.0.0.1:8765";
    /** Random secret sent with every request. The Termux server pins the first one it sees, so other apps
     *  on the phone cannot use the server to read notifications or notes, or to trigger actions. */
    static String token = "";
    static final int RATE = 16000;
    static final String TERMUX_HOME = "/data/data/com.termux/files/home";

    final Handler ui = new Handler(Looper.getMainLooper());
    FrameLayout root;
    LinearLayout card, replyBox;
    View stateDot;
    GradientDrawable dotBg;
    TextView heardView, replyView, statusView;
    WaveView wave;
    TextToSpeech tts;
    boolean ttsReady, closing;
    volatile boolean stopRec;
    volatile boolean stopPlay;
    volatile int speakGen;
    volatile AudioTrack activeTrack;
    boolean followUp;
    boolean focusHeld;
    float speechRate = 1.0f;

    final AudioManager.OnAudioFocusChangeListener focusListener = new AudioManager.OnAudioFocusChangeListener() {
        public void onAudioFocusChange(int c) { }
    };
    static double savedFloor = -1;
    volatile boolean specBusy;
    volatile int specTag = -1;
    volatile String specText;
    Runnable afterSpeak;

    int dp(float v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics());
    }

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        speechRate = getSharedPreferences("vivi", MODE_PRIVATE).getFloat("rate", 1.0f);
        token = getSharedPreferences("vivi", MODE_PRIVATE).getString("token", "");
        if (token.isEmpty()) {
            byte[] r = new byte[24];
            new java.security.SecureRandom().nextBytes(r);
            StringBuilder hex = new StringBuilder();
            for (byte x : r) hex.append(String.format("%02x", x & 0xff));
            token = hex.toString();
            getSharedPreferences("vivi", MODE_PRIVATE).edit().putString("token", token).apply();
        }
        buildUi();
        if (savedFloor < 0) savedFloor = getSharedPreferences("vivi", MODE_PRIVATE).getFloat("floor", 0f);
        tts = new TextToSpeech(this, new TextToSpeech.OnInitListener() {
            public void onInit(int status) {
                if (status == TextToSpeech.SUCCESS) {
                    tts.setLanguage(new Locale("vi", "VN"));
                    tts.setSpeechRate(speechRate);
                    ttsReady = true;
                }
            }
        }, "com.google.android.tts");
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            public void onStart(String id) { }
            public void onError(String id) { onDone(id); }
            public void onDone(String id) {
                if (id != null && id.startsWith("warm")) return;
                ui.post(new Runnable() { public void run() {
                    wave.level = 0f;
                    Runnable r = afterSpeak;
                    afterSpeak = null;
                    if (r != null) r.run();
                }});
            }
        });
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED
                || checkSelfPermission("com.termux.permission.RUN_COMMAND") != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO, "com.termux.permission.RUN_COMMAND"}, 1);
        } else {
            begin();
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) begin();
        else { status("Cấp quyền micro để mình nghe nhé", WaveView.THINK); closeLater(2500); }
    }

    void buildUi() {
        root = new FrameLayout(this);
        root.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { cancel(); }
        });

        card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(20), dp(16), dp(20), dp(18));
        GradientDrawable bg = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                new int[]{Color.argb(246, 22, 25, 36), Color.argb(252, 13, 15, 23)});
        bg.setCornerRadius(dp(26));
        bg.setStroke(dp(1), Color.argb(38, 255, 255, 255));
        card.setBackground(bg);
        card.setClickable(true);
        card.setElevation(dp(18));

        LayoutTransition lt = new LayoutTransition();
        lt.enableTransitionType(LayoutTransition.CHANGING);
        lt.setDuration(180);
        card.setLayoutTransition(lt);

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);

        stateDot = new View(this);
        dotBg = new GradientDrawable();
        dotBg.setShape(GradientDrawable.OVAL);
        dotBg.setColor(Color.rgb(56, 189, 248));
        stateDot.setBackground(dotBg);
        LinearLayout.LayoutParams dotLp = new LinearLayout.LayoutParams(dp(8), dp(8));
        dotLp.rightMargin = dp(9);
        header.addView(stateDot, dotLp);

        statusView = makeText(13, Color.argb(210, 186, 198, 228), true, Gravity.START);
        statusView.setLetterSpacing(0.03f);
        LinearLayout.LayoutParams stLp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        header.addView(statusView, stLp);

        TextView closeBtn = makeText(13, Color.argb(190, 210, 218, 240), true, Gravity.CENTER);
        closeBtn.setText("✕");
        GradientDrawable closeBg = new GradientDrawable();
        closeBg.setShape(GradientDrawable.OVAL);
        closeBg.setColor(Color.argb(24, 255, 255, 255));
        closeBtn.setBackground(closeBg);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { cancel(); }
        });
        header.addView(closeBtn, new LinearLayout.LayoutParams(dp(28), dp(28)));

        card.addView(header, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        heardView = makeText(19, Color.rgb(248, 250, 252), true, Gravity.START);
        heardView.setMaxLines(3);
        heardView.setLineSpacing(0, 1.12f);
        heardView.setVisibility(View.GONE);
        LinearLayout.LayoutParams hLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        hLp.topMargin = dp(12);
        card.addView(heardView, hLp);

        replyBox = new LinearLayout(this);
        replyBox.setOrientation(LinearLayout.VERTICAL);
        replyBox.setPadding(dp(14), dp(11), dp(14), dp(11));
        GradientDrawable rBg = new GradientDrawable();
        rBg.setColor(Color.argb(20, 255, 255, 255));
        rBg.setCornerRadius(dp(16));
        rBg.setStroke(dp(1), Color.argb(24, 148, 163, 184));
        replyBox.setBackground(rBg);
        replyBox.setVisibility(View.GONE);

        replyView = makeText(16, Color.rgb(226, 232, 240), false, Gravity.START);
        replyView.setLineSpacing(0, 1.22f);
        replyView.setMaxLines(6);
        replyBox.addView(replyView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout.LayoutParams rbLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rbLp.topMargin = dp(10);
        card.addView(replyBox, rbLp);

        wave = new WaveView(this);
        LinearLayout.LayoutParams wLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(48));
        wLp.topMargin = dp(14);
        card.addView(wave, wLp);

        FrameLayout.LayoutParams cardLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM);
        cardLp.setMargins(dp(14), dp(14), dp(14), dp(16));
        root.addView(card, cardLp);
        setContentView(root);
        getWindow().setNavigationBarColor(Color.TRANSPARENT);

        card.setTranslationY(dp(40));
        card.setAlpha(0f);
        card.animate().translationY(0f).alpha(1f).setDuration(220)
                .setInterpolator(new DecelerateInterpolator()).start();
    }

    TextView makeText(int sp, int color, boolean medium, int gravity) {
        TextView t = new TextView(this);
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        t.setTextColor(color);
        t.setGravity(gravity);
        t.setTypeface(Typeface.create(medium ? "sans-serif-medium" : "sans-serif", Typeface.NORMAL));
        return t;
    }

    void showHeard(final String s) {
        if (s == null || s.trim().isEmpty()) return;
        if (heardView.getVisibility() != View.VISIBLE) {
            heardView.setAlpha(0f);
            heardView.setVisibility(View.VISIBLE);
            heardView.setText(s);
            heardView.animate().alpha(1f).setDuration(160).start();
        } else if (!s.equals(heardView.getText().toString())) {
            heardView.setText(s);
        }
    }

    void showReply(final String s) {
        if (s == null || s.trim().isEmpty()) {
            replyBox.setVisibility(View.GONE);
            return;
        }
        replyView.setText(s);
        if (replyBox.getVisibility() != View.VISIBLE) {
            replyBox.setAlpha(0f);
            replyBox.setTranslationY(dp(4));
            replyBox.setVisibility(View.VISIBLE);
            replyBox.animate().alpha(1f).translationY(0f).setDuration(180).start();
        }
    }

    void setModeUi(final int m) {
        wave.mode = m;
        final int col = (m == WaveView.LISTEN) ? Color.rgb(56, 189, 248)
                : (m == WaveView.SPEAK) ? Color.rgb(52, 211, 153)
                : Color.rgb(167, 139, 250);
        ui.post(new Runnable() {
            public void run() {
                dotBg.setColor(col);
            }
        });
    }

    void status(final String s, final int mode) {
        setModeUi(mode);
        ui.post(new Runnable() { public void run() { statusView.setText(s); } });
    }

    void grabAudioFocus() {
        AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        focusHeld = am.requestAudioFocus(focusListener, AudioManager.STREAM_MUSIC,
                AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED;
    }

    void releaseAudioFocus() {
        if (!focusHeld) return;
        focusHeld = false;
        ((AudioManager) getSystemService(Context.AUDIO_SERVICE)).abandonAudioFocus(focusListener);
    }

    void begin() {
        grabAudioFocus();
        new Thread(new Runnable() { public void run() {
            if (!serverUp(500)) {
                status("Đang khởi động dịch vụ…", WaveView.THINK);
                startTermux();
                long t0 = System.currentTimeMillis();
                while (!serverUp(800)) {
                    if (System.currentTimeMillis() - t0 > 45000 || closing) {
                        status("Chưa kết nối được Termux (python ~/vivi.py --serve)", WaveView.THINK);
                        closeLater(6000);
                        return;
                    }
                    sleep(700);
                }
            }
            listen();
        }}).start();
    }

    void listen() {
        if (closing) return;
        if (!followUp) ui.post(new Runnable() { public void run() {
            heardView.setText("");
            heardView.setVisibility(View.GONE);
            replyView.setText("");
            replyBox.setVisibility(View.GONE);
        }});
        status(followUp ? "Đang nghe tiếp…" : "Đang nghe…", WaveView.LISTEN);
        new Thread(new Runnable() { public void run() { record(); } }).start();
    }

    void record() {
        int min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord rec = new AudioRecord(MediaRecorder.AudioSource.MIC, RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, RATE * 2));
        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
            status("Micro đang bận, thử lại sau nhé", WaveView.THINK);
            closeLater(2000);
            return;
        }
        ByteArrayOutputStream pcm = new ByteArrayOutputStream();
        short[] buf = new short[RATE / 10];
        double[] first = new double[4];
        int n = 0, loud = 0, lastLoud = -1, firstLoud = -1, run = 0;
        double floor = 0, prevSample = 0;
        boolean spoke = false;
        stopRec = false;
        while (specBusy) sleep(10);
        specTag = -1;
        specText = null;
        rec.startRecording();
        while (!stopRec && !closing) {
            int got = 0;
            while (got < buf.length) {
                int k = rec.read(buf, got, buf.length - got);
                if (k <= 0) break;
                got += k;
            }
            double sum = 0, esum = 0;
            byte[] bytes = new byte[got * 2];
            for (int i = 0; i < got; i++) {
                sum += (double) buf[i] * buf[i];
                double e = buf[i] - 0.95 * prevSample;
                prevSample = buf[i];
                esum += e * e;
                bytes[2 * i] = (byte) (buf[i] & 0xff);
                bytes[2 * i + 1] = (byte) ((buf[i] >> 8) & 0xff);
            }
            pcm.write(bytes, 0, bytes.length);
            double rms = Math.sqrt(sum / Math.max(1, got));
            double erms = Math.sqrt(esum / Math.max(1, got));
            wave.level = (float) Math.min(1.0, rms / 2400.0);
            if (n >= 1 && n <= 4) first[n - 1] = erms;
            if (n == 4) {
                double[] f = first.clone();
                java.util.Arrays.sort(f);
                floor = Math.max(20, (f[1] + f[2]) / 2);
                if (savedFloor > 0) floor = Math.min(floor, savedFloor * 1.5);
            }
            n++;
            if (n <= (followUp && savedFloor > 0 ? 1 : 5)) {
                if (n == 1 && followUp && savedFloor > 0) floor = savedFloor;
                continue;
            }
            double thr = Math.max(floor, 40);
            boolean isLoud = erms > thr && voicing(buf, got) > 0.7;
            run = isLoud ? run + 1 : 0;
            if (isLoud && (run >= 2 || spoke)) {
                if (firstLoud < 0) firstLoud = n - run;
                loud++;
                lastLoud = n - 1;
                spoke = true;
            }
            if (!isLoud) floor = 0.92 * floor + 0.08 * erms;

            if (spoke && loud >= 3 && n - 1 - lastLoud >= 3 && specTag != lastLoud && !specBusy) {
                final byte[] snap = wav(trim(pcm.toByteArray(), firstLoud, lastLoud));
                final int tag = lastLoud;
                specBusy = true;
                specTag = tag;
                specText = null;
                new Thread(new Runnable() { public void run() {
                    try { specText = hear(snap); } catch (Exception e) { specText = null; }
                    finally { specBusy = false; }
                }}).start();
            }
            if (spoke && loud >= 3 && n - 1 - lastLoud >= 7) break;
            if (!spoke && n >= (followUp ? 45 : 55)) break;
            if (n >= 120) break;
        }
        rec.stop();
        rec.release();
        wave.level = 0f;
        if (floor > 0) {
            savedFloor = floor;
            getSharedPreferences("vivi", MODE_PRIVATE).edit().putFloat("floor", (float) floor).apply();
        }
        if (closing) return;
        if (!spoke || loud < 3) {
            if (followUp) { close(120); return; }
            status("Chưa nghe thấy giọng nói…", WaveView.THINK);
            close(1800);
            return;
        }
        status("Đang xử lý…", WaveView.THINK);
        try {
            long t = System.currentTimeMillis();
            while (specBusy && specTag == lastLoud && System.currentTimeMillis() - t < 8000) sleep(15);
            String heard = (specTag == lastLoud && specText != null) ? specText
                    : hear(wav(trim(pcm.toByteArray(), firstLoud, lastLoud)));
            final String h = heard;
            ui.post(new Runnable() { public void run() { showHeard(cap(h)); } });
            JSONObject body = new JSONObject();
            body.put("text", heard);
            JSONObject res = new JSONObject(post("/act", body.toString().getBytes("UTF-8"),
                    "application/json", batteryHeader()));
            show(res);
        } catch (Exception e) {
            status("Lỗi: " + e.getMessage(), WaveView.THINK);
            closeLater(3000);
        }
    }

    void dispatchMediaPlay() {
        try {
            AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
            am.dispatchMediaKeyEvent(new KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_MEDIA_PLAY));
            am.dispatchMediaKeyEvent(new KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_MEDIA_PLAY));
        } catch (Exception e) { }
    }

    void show(final JSONObject res) {
        ui.post(new Runnable() { public void run() {
            String heard = res.optString("heard", "");
            String reply = res.optString("reply", "");
            if (heard.isEmpty()) {
                showHeard("…");
                reply = "Mình nghe chưa rõ, bạn nói lại nhé?";
            } else {
                showHeard(cap(heard));
            }
            showReply(reply);
            status("Đang trả lời", WaveView.SPEAK);
            final boolean again = res.optBoolean("listen_again", false);
            JSONArray devs = res.optJSONArray("devices");
            if (devs != null) for (int i = 0; i < devs.length(); i++) doDevice(devs.optJSONObject(i));
            final JSONArray intents = res.optJSONArray("intents");
            final boolean launches = intents != null && intents.length() > 0;
            final boolean finish = res.optBoolean("end", false);
            afterSpeak = new Runnable() { public void run() {
                if (closing) return;
                if (launches) {
                    releaseAudioFocus();
                    boolean forcePlay = false;
                    for (int i = 0; i < intents.length(); i++) {
                        JSONObject it = intents.optJSONObject(i);
                        if (it != null && it.optBoolean("force_play", false)) forcePlay = true;
                        launch(it);
                    }
                    if (forcePlay) {
                        root.setVisibility(View.GONE);
                        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND);
                        ui.postDelayed(new Runnable() { public void run() { dispatchMediaPlay(); } }, 450);
                        ui.postDelayed(new Runnable() { public void run() { dispatchMediaPlay(); } }, 950);
                        close(1020);
                    } else {
                        close(100);
                    }
                } else if (finish && !again) {
                    close(240);
                } else {
                    followUp = true;
                    listen();
                }
            }};
            speak(reply);
        }});
    }

    void stopSpeech() {
        stopPlay = true;
        speakGen++;
        AudioTrack tr = activeTrack;
        activeTrack = null;
        if (tr != null) {
            try { tr.pause(); tr.flush(); tr.release(); } catch (Exception e) { }
        }
        if (tts != null) {
            try { tts.stop(); } catch (Exception e) { }
        }
        wave.level = 0f;
    }

    void speakFallback(final String s) {
        ui.post(new Runnable() { public void run() {
            if (closing) return;
            if (!ttsReady || s.isEmpty()) {
                ui.postDelayed(new Runnable() { public void run() {
                    Runnable r = afterSpeak; afterSpeak = null; if (r != null) r.run();
                }}, 900);
                return;
            }
            HashMap<String, String> p = new HashMap<String, String>();
            p.put(TextToSpeech.Engine.KEY_PARAM_UTTERANCE_ID, "u" + System.nanoTime());
            tts.speak(s, TextToSpeech.QUEUE_FLUSH, p);
        }});
    }

    void speak(final String s) {
        if (s == null || s.trim().isEmpty()) {
            ui.post(new Runnable() { public void run() {
                Runnable r = afterSpeak; afterSpeak = null; if (r != null) r.run();
            }});
            return;
        }
        stopSpeech();
        stopPlay = false;
        final int gen = ++speakGen;
        new Thread(new Runnable() { public void run() {
            HttpURLConnection c = null;
            AudioTrack track = null;
            try {
                JSONObject req = new JSONObject();
                req.put("text", s);
                byte[] body = req.toString().getBytes("UTF-8");
                c = (HttpURLConnection) new URL(SERVER + "/tts_stream").openConnection();
                c.setConnectTimeout(1200);
                c.setReadTimeout(25000);
                c.setDoOutput(true);
                c.setRequestMethod("POST");
                c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                c.setRequestProperty("X-Vivi-Token", token);
                c.setFixedLengthStreamingMode(body.length);
                OutputStream os = c.getOutputStream();
                os.write(body);
                os.close();

                int code = c.getResponseCode();
                String srHdr = c.getHeaderField("X-Sample-Rate");
                if (code != 200 || srHdr == null) {
                    c.disconnect();
                    if (!closing && !stopPlay && gen == speakGen) speakFallback(s);
                    return;
                }
                int sr = 48000;
                try { sr = Integer.parseInt(srHdr.trim()); } catch (Exception e) { sr = 48000; }
                int minBuf = AudioTrack.getMinBufferSize(sr, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
                int bufSize = Math.max(minBuf, sr / 2);
                track = new AudioTrack(
                        new AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_ASSISTANT)
                                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                                .build(),
                        new AudioFormat.Builder()
                                .setSampleRate(sr)
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                                .build(),
                        bufSize,
                        AudioTrack.MODE_STREAM,
                        AudioManager.AUDIO_SESSION_ID_GENERATE);

                if (Build.VERSION.SDK_INT >= 23 && Math.abs(speechRate - 1.0f) > 0.03f) {
                    try {
                        track.setPlaybackParams(new PlaybackParams().setSpeed(speechRate).setPitch(1.0f));
                    } catch (Exception e) { }
                }
                activeTrack = track;
                track.play();

                InputStream in = c.getInputStream();
                byte[] buf = new byte[4096];
                byte carry = 0;
                boolean hasCarry = false;
                long totalBytes = 0;
                while (!closing && !stopPlay && gen == speakGen) {
                    int k = in.read(buf);
                    if (k <= 0) break;
                    byte[] writeBuf;
                    int writeLen;
                    if (hasCarry) {
                        writeBuf = new byte[k + 1];
                        writeBuf[0] = carry;
                        System.arraycopy(buf, 0, writeBuf, 1, k);
                        writeLen = k + 1;
                        hasCarry = false;
                    } else {
                        writeBuf = buf;
                        writeLen = k;
                    }
                    if ((writeLen & 1) == 1) {
                        carry = writeBuf[writeLen - 1];
                        writeLen--;
                        hasCarry = true;
                    }
                    if (writeLen <= 0) continue;
                    double sq = 0;
                    int samples = writeLen / 2;
                    for (int i = 0; i < writeLen; i += 2) {
                        short sm = (short) ((writeBuf[i] & 0xff) | (writeBuf[i + 1] << 8));
                        sq += (double) sm * sm;
                    }
                    double rms = Math.sqrt(sq / Math.max(1, samples));
                    wave.level = (float) Math.min(1.0, rms / 5200.0);

                    int off = 0;
                    while (off < writeLen && !closing && !stopPlay && gen == speakGen) {
                        int w = track.write(writeBuf, off, writeLen - off);
                        if (w <= 0) break;
                        off += w;
                        totalBytes += w;
                    }
                }
                in.close();
                long totalFrames = totalBytes / 2;
                long deadline = System.currentTimeMillis() + (long) (totalFrames * 1000.0 / Math.max(1, sr * speechRate)) + 450L;
                while (!closing && !stopPlay && gen == speakGen && System.currentTimeMillis() < deadline) {
                    int head = track.getPlaybackHeadPosition();
                    if (head >= totalFrames - sr / 40) break;
                    sleep(18);
                }
                wave.level = 0f;
                try { track.stop(); track.release(); } catch (Exception e) { }
                if (activeTrack == track) activeTrack = null;
                c.disconnect();
                if (!closing && !stopPlay && gen == speakGen) {
                    ui.post(new Runnable() { public void run() {
                        Runnable r = afterSpeak; afterSpeak = null; if (r != null) r.run();
                    }});
                }
            } catch (Exception e) {
                wave.level = 0f;
                if (track != null) {
                    try { track.release(); } catch (Exception e2) { }
                    if (activeTrack == track) activeTrack = null;
                }
                if (c != null) c.disconnect();
                if (!closing && !stopPlay && gen == speakGen) speakFallback(s);
            }
        }}).start();
    }

    void launch(JSONObject it) {
        if (it == null) return;
        try {
            String action = it.optString("action");
            String pkg = it.isNull("package") ? null : it.optString("package");
            String cat = it.isNull("category") ? null : it.optString("category");
            String type = it.isNull("type") ? null : it.optString("type");
            String data = it.isNull("data") || !it.has("data") ? null : it.optString("data");
            Intent i;
            if (Intent.ACTION_MAIN.equals(action) && Intent.CATEGORY_LAUNCHER.equals(cat) && pkg != null) {
                i = getPackageManager().getLaunchIntentForPackage(pkg);
                if (i == null) { showReply("Máy chưa cài ứng dụng này."); return; }
            } else {
                i = new Intent(action);
                if (pkg != null) i.setPackage(pkg);
                if (cat != null) i.addCategory(cat);
                if (data != null && type != null) i.setDataAndType(Uri.parse(data), type);
                else if (data != null) i.setData(Uri.parse(data));
                else if (type != null) i.setType(type);
                JSONObject ex = it.optJSONObject("extras");
                if (ex != null) {
                    Iterator<String> keys = ex.keys();
                    while (keys.hasNext()) {
                        String k = keys.next();
                        Object v = ex.get(k);
                        if (v instanceof Boolean) i.putExtra(k, (Boolean) v);
                        else if (v instanceof Integer) i.putExtra(k, (Integer) v);
                        else if (v instanceof Long) i.putExtra(k, ((Long) v).intValue());
                        else i.putExtra(k, String.valueOf(v));
                    }
                }
            }
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
        } catch (ActivityNotFoundException e) {
            showReply("Máy chưa cài ứng dụng này.");
        } catch (Exception e) {
            showReply("Không mở được: " + e.getMessage());
        }
    }

    void doDevice(JSONObject d) {
        if (d == null) return;
        try {
            String kind = d.optString("kind");
            if ("torch".equals(kind)) {
                CameraManager cm = (CameraManager) getSystemService(Context.CAMERA_SERVICE);
                for (String id : cm.getCameraIdList()) {
                    Boolean flash = cm.getCameraCharacteristics(id).get(CameraCharacteristics.FLASH_INFO_AVAILABLE);
                    if (flash != null && flash) { cm.setTorchMode(id, d.optBoolean("on", true)); break; }
                }
            } else if ("media".equals(kind)) {
                String k = d.optString("key", "play");
                int code = "pause".equals(k) ? KeyEvent.KEYCODE_MEDIA_PAUSE : "next".equals(k) ? KeyEvent.KEYCODE_MEDIA_NEXT
                        : "previous".equals(k) ? KeyEvent.KEYCODE_MEDIA_PREVIOUS : KeyEvent.KEYCODE_MEDIA_PLAY;
                AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
                am.dispatchMediaKeyEvent(new KeyEvent(KeyEvent.ACTION_DOWN, code));
                am.dispatchMediaKeyEvent(new KeyEvent(KeyEvent.ACTION_UP, code));
            } else if ("speech".equals(kind)) {
                float r = (float) d.optDouble("rate", 1.0);
                speechRate = r;
                if (tts != null) tts.setSpeechRate(r);
                getSharedPreferences("vivi", MODE_PRIVATE).edit().putFloat("rate", r).apply();
            } else if ("volume".equals(kind)) {
                AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
                int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
                int v = d.has("delta")
                        ? am.getStreamVolume(AudioManager.STREAM_MUSIC) + Math.round(d.optInt("delta") / 15f * max)
                        : Math.round(d.optInt("level", 7) / 15f * max);
                v = Math.max(0, Math.min(max, v));
                am.setStreamVolume(AudioManager.STREAM_MUSIC, v, AudioManager.FLAG_SHOW_UI);
            }
        } catch (Exception e) {
            showReply("Không làm được: " + e.getMessage());
        }
    }

    static String cap(String s) {
        return s.isEmpty() ? s : Character.toUpperCase(s.charAt(0)) + s.substring(1);
    }

    void runTermuxCmd(String script) {
        Intent i = new Intent();
        i.setClassName("com.termux", "com.termux.app.RunCommandService");
        i.setAction("com.termux.RUN_COMMAND");
        i.putExtra("com.termux.RUN_COMMAND_PATH", "/data/data/com.termux/files/usr/bin/bash");
        i.putExtra("com.termux.RUN_COMMAND_ARGUMENTS", new String[]{"-c",
                "export HOME=" + TERMUX_HOME + " PATH=/data/data/com.termux/files/usr/bin:$PATH; " + script});
        i.putExtra("com.termux.RUN_COMMAND_WORKDIR", TERMUX_HOME);
        i.putExtra("com.termux.RUN_COMMAND_BACKGROUND", true);
        try {
            Method m = Context.class.getMethod("startForegroundService", Intent.class);
            m.invoke(this, i);
        } catch (Exception e) {
            try { startService(i); } catch (Exception e2) { status("Không gọi được Termux: " + e2.getMessage(), WaveView.THINK); }
        }
    }

    void startTermux() {
        runTermuxCmd("bash $HOME/start_server.sh >/dev/null 2>&1; exec python $HOME/vivi.py --serve > $HOME/vivi_serve.log 2>&1");
    }

    static String hear(byte[] wavBytes) throws Exception {
        return new JSONObject(post("/hear", wavBytes, "audio/wav")).optString("heard", "");
    }

    static boolean serverUp(int timeout) {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(SERVER + "/").openConnection();
            c.setConnectTimeout(timeout);
            c.setReadTimeout(timeout);
            boolean ok = c.getResponseCode() == 200;
            c.disconnect();
            return ok;
        } catch (Exception e) {
            return false;
        }
    }

    static String post(String path, byte[] body, String type) throws Exception {
        return post(path, body, type, null);
    }

    String batteryHeader() {
        try {
            Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            int lvl = b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1), sc = b.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
            int plugged = b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0);
            return Math.round(lvl * 100f / sc) + "," + (plugged != 0 ? 1 : 0);
        } catch (Exception e) {
            return null;
        }
    }

    static String post(String path, byte[] body, String type, String battery) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(SERVER + path).openConnection();
        c.setConnectTimeout(2000);
        c.setReadTimeout(60000);
        c.setDoOutput(true);
        c.setRequestMethod("POST");
        c.setRequestProperty("Content-Type", type);
        c.setRequestProperty("X-Vivi-Token", token);
        if (battery != null) c.setRequestProperty("X-Battery", battery);
        c.setFixedLengthStreamingMode(body.length);
        OutputStream o = c.getOutputStream();
        o.write(body);
        o.close();
        InputStream in = c.getInputStream();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] b = new byte[8192];
        int k;
        while ((k = in.read(b)) > 0) out.write(b, 0, k);
        in.close();
        c.disconnect();
        return out.toString("UTF-8");
    }

    static double voicing(short[] x, int len) {
        double best = 0;
        for (int off = 0; off + 480 <= len && off <= 1120; off += 560) {
            double mean = 0;
            for (int i = 0; i < 480; i++) mean += x[off + i];
            mean /= 480;
            double[] w = new double[480];
            for (int i = 0; i < 480; i++) w[i] = x[off + i] - mean;
            for (int lag = 40; lag <= 200; lag += 2) {
                double ab = 0, aa = 0, bb = 0;
                for (int i = 0; i + lag < 480; i++) {
                    double a = w[i], b = w[i + lag];
                    ab += a * b;
                    aa += a * a;
                    bb += b * b;
                }
                double r = ab / Math.sqrt(aa * bb + 1e-9);
                if (r > best) best = r;
            }
        }
        return best;
    }

    static byte[] trim(byte[] pcm, int firstLoud, int lastLoud) {
        int frame = RATE / 10 * 2;
        int a = Math.max(0, (firstLoud - 6) * frame);
        int b = Math.min(pcm.length, (lastLoud + 6) * frame);
        if (firstLoud < 0 || b <= a) return pcm;
        byte[] out = new byte[b - a];
        System.arraycopy(pcm, a, out, 0, b - a);
        return out;
    }

    static byte[] wav(byte[] pcm) {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        int len = pcm.length;
        writeStr(o, "RIFF"); writeInt(o, 36 + len); writeStr(o, "WAVE");
        writeStr(o, "fmt "); writeInt(o, 16); writeShort(o, 1); writeShort(o, 1);
        writeInt(o, RATE); writeInt(o, RATE * 2); writeShort(o, 2); writeShort(o, 16);
        writeStr(o, "data"); writeInt(o, len);
        o.write(pcm, 0, len);
        return o.toByteArray();
    }

    static void writeStr(ByteArrayOutputStream o, String s) { for (char ch : s.toCharArray()) o.write(ch); }
    static void writeInt(ByteArrayOutputStream o, int v) { for (int i = 0; i < 4; i++) o.write((v >> (8 * i)) & 0xff); }
    static void writeShort(ByteArrayOutputStream o, int v) { o.write(v & 0xff); o.write((v >> 8) & 0xff); }

    static void sleep(long ms) { try { Thread.sleep(ms); } catch (InterruptedException e) { } }

    void cancel() {
        stopRec = true;
        afterSpeak = null;
        stopSpeech();
        new Thread(new Runnable() { public void run() {
            try { post("/cancel", new byte[0], "text/plain"); } catch (Exception e) { }
        }}).start();
        close(0);
    }

    void closeLater(final long ms) {
        ui.post(new Runnable() { public void run() { close(ms); } });
    }

    void close(long ms) {
        ui.postDelayed(new Runnable() { public void run() {
            if (closing) return;
            closing = true;
            stopSpeech();
            releaseAudioFocus();
            finish();
        }}, ms);
    }

    @Override
    protected void onDestroy() {
        closing = true;
        stopRec = true;
        stopSpeech();
        releaseAudioFocus();
        if (tts != null) tts.shutdown();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() { cancel(); }

    static class WaveView extends View {
        static final int LISTEN = 0, THINK = 1, SPEAK = 2;
        static final int BARS = 23;
        volatile int mode = THINK;
        volatile float level;
        final float[] heights = new float[BARS];
        final Paint barPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint glowPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final RectF rect = new RectF();
        final long t0 = System.nanoTime();
        int lastW = -1;

        WaveView(Context c) {
            super(c);
        }

        void updateShaders(int w, int h) {
            if (w == lastW || w <= 0) return;
            lastW = w;
            barPaint.setShader(new LinearGradient(0, 0, w, 0,
                    new int[]{Color.rgb(56, 189, 248), Color.rgb(129, 140, 248), Color.rgb(192, 132, 252), Color.rgb(52, 211, 153)},
                    new float[]{0f, 0.36f, 0.72f, 1f}, Shader.TileMode.CLAMP));
            glowPaint.setShader(new LinearGradient(0, 0, w, 0,
                    new int[]{Color.argb(42, 56, 189, 248), Color.argb(56, 129, 140, 248), Color.argb(42, 52, 211, 153)},
                    new float[]{0f, 0.5f, 1f}, Shader.TileMode.CLAMP));
        }

        @Override
        protected void onDraw(Canvas c) {
            int w = getWidth(), h = getHeight();
            if (w <= 0 || h <= 0) return;
            updateShaders(w, h);
            float t = (System.nanoTime() - t0) / 1e9f;
            float lv = level;
            float mid = (BARS - 1) * 0.5f;

            float span = Math.min(w * 0.76f, h * 5.2f);
            float step = span / BARS;
            float barW = Math.max(3f, step * 0.52f);
            float startX = (w - (BARS - 1) * step - barW) * 0.5f;
            float cy = h * 0.5f;
            float minH = Math.max(5f, barW);
            float maxH = h * 0.88f;

            for (int i = 0; i < BARS; i++) {
                float dist = Math.abs(i - mid) / mid;
                float env = (float) Math.cos(dist * 1.35f);
                if (env < 0.15f) env = 0.15f;
                float target;
                if (mode == THINK) {
                    float wave1 = 0.5f + 0.5f * (float) Math.sin(t * 5.4f - i * 0.42f);
                    target = minH + (maxH * 0.42f) * env * (0.25f + 0.75f * wave1);
                } else {
                    float active = Math.max(0.05f, lv);
                    float speed = (mode == SPEAK) ? 10.5f : 8.2f;
                    float ripple = 0.55f + 0.45f * (float) Math.sin(t * speed + i * 0.85f) * (float) Math.cos(t * 4.3f - i * 0.35f);
                    target = minH + (maxH - minH) * env * Math.min(1f, active * (0.65f + 0.75f * ripple));
                }
                float alpha = (target > heights[i]) ? 0.38f : 0.22f;
                heights[i] += (target - heights[i]) * alpha;
                float bh = Math.max(minH, Math.min(maxH, heights[i]));
                float x = startX + i * step;

                rect.set(x - barW * 0.35f, cy - bh * 0.62f, x + barW * 1.35f, cy + bh * 0.62f);
                c.drawRoundRect(rect, barW, barW, glowPaint);

                rect.set(x, cy - bh * 0.5f, x + barW, cy + bh * 0.5f);
                c.drawRoundRect(rect, barW * 0.5f, barW * 0.5f, barPaint);
            }
            postInvalidateOnAnimation();
        }
    }
}
