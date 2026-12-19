package io.github.minhhoang2007.vivi;

import android.accessibilityservice.AccessibilityService;
import android.content.Context;
import android.content.Intent;
import android.media.AudioManager;
import android.os.Handler;
import android.os.Looper;
import android.os.Vibrator;
import android.view.KeyEvent;
import android.view.accessibility.AccessibilityEvent;

/** Hold Volume Up + Volume Down together for ~0.35 s to open Vivi. Only the two volume keys are read. */
public class KeyService extends AccessibilityService {
    final Handler h = new Handler(Looper.getMainLooper());
    boolean up, down, fired;
    int volBefore = -1;

    final Runnable trigger = new Runnable() {
        public void run() {
            if (!(up && down) || fired) return;
            fired = true;
            AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
            if (volBefore >= 0) am.setStreamVolume(AudioManager.STREAM_MUSIC, volBefore, 0);   // restore the volume from before the press
            try { ((Vibrator) getSystemService(Context.VIBRATOR_SERVICE)).vibrate(25); } catch (Exception e) { }
            Intent i = new Intent(KeyService.this, MainActivity.class);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            startActivity(i);
        }
    };

    @Override
    protected boolean onKeyEvent(KeyEvent e) {
        int c = e.getKeyCode();
        if (c != KeyEvent.KEYCODE_VOLUME_UP && c != KeyEvent.KEYCODE_VOLUME_DOWN) return false;
        boolean pressed = e.getAction() == KeyEvent.ACTION_DOWN;
        if (pressed && !up && !down) {
            volBefore = ((AudioManager) getSystemService(Context.AUDIO_SERVICE)).getStreamVolume(AudioManager.STREAM_MUSIC);
            fired = false;
        }
        if (c == KeyEvent.KEYCODE_VOLUME_UP) up = pressed; else down = pressed;
        if (up && down) {
            if (e.getRepeatCount() == 0) {
                h.removeCallbacks(trigger);
                h.postDelayed(trigger, 350);
            }
            return true;               // both held: swallow the keys so the volume does not change
        }
        h.removeCallbacks(trigger);
        if (!up && !down && fired) return true;   // releasing after the trigger: swallow too
        return false;                  // a single key press behaves as normal
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) { }

    @Override
    public void onInterrupt() { }
}
