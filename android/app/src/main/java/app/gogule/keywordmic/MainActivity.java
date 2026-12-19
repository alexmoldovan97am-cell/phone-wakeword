package app.gogule.keywordmic;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.widget.Button;
import android.widget.EditText;
import android.widget.SeekBar;
import android.widget.TextView;

import java.util.ArrayList;

public class MainActivity extends Activity {
    private static final int REQ = 1;
    private static final int MIN_GAIN = 1;

    private TextView status;
    private TextView level;
    private EditText host;
    private EditText port;
    private Button toggle;
    private SharedPreferences p;
    private boolean running;

    private final Handler tick = new Handler();
    private final Runnable ui = new Runnable() {
        @Override
        public void run() {
            status.setText(ListenService.STATUS);
            level.setText("nivel " + ListenService.LEVEL + "  sens x" + ListenService.GAIN);
            if (running != ListenService.ACTIVE) {
                running = ListenService.ACTIVE;
                render();
            }
            tick.postDelayed(this, 150);
        }
    };

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.activity_main);
        status = findViewById(R.id.status);
        level = findViewById(R.id.level);
        toggle = findViewById(R.id.toggle);
        host = findViewById(R.id.host);
        port = findViewById(R.id.port);
        SeekBar gate = findViewById(R.id.gate);

        p = getSharedPreferences("km", MODE_PRIVATE);
        host.setText(p.getString("host", "192.168.1.10"));
        port.setText(String.valueOf(p.getInt("port", 9011)));
        running = p.getBoolean("running", false) || ListenService.ACTIVE;
        gate.setMax(16 - MIN_GAIN);
        gate.setProgress(Math.max(0, Math.min(15, p.getInt("gain", 4) - MIN_GAIN)));
        ListenService.GAIN = gate.getProgress() + MIN_GAIN;
        gate.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar s, int v, boolean u) {
                int g = v + MIN_GAIN;
                ListenService.GAIN = g;
                p.edit().putInt("gain", g).apply();
            }

            @Override
            public void onStartTrackingTouch(SeekBar s) {
            }

            @Override
            public void onStopTrackingTouch(SeekBar s) {
            }
        });

        toggle.setOnClickListener(v -> {
            if (running) stop();
            else ensurePerms();
        });
        if (running) start();
        else status.setText("Oprit");
        render();
        tick.postDelayed(ui, 150);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        tick.removeCallbacksAndMessages(null);
    }

    private void ensurePerms() {
        ArrayList<String> need = new ArrayList<>();
        for (String perm : new String[]{Manifest.permission.RECORD_AUDIO,
                Manifest.permission.POST_NOTIFICATIONS}) {
            if (checkSelfPermission(perm) != PackageManager.PERMISSION_GRANTED) need.add(perm);
        }
        if (need.isEmpty()) start();
        else requestPermissions(need.toArray(new String[0]), REQ);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        if (code == REQ && checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED) {
            start();
        } else {
            status.setText("Fara microfon");
        }
    }

    private void start() {
        p.edit().putString("host", host.getText().toString().trim())
                .putInt("port", parseInt(port.getText().toString(), 9011)).apply();
        startForegroundService(new Intent(this, ListenService.class)
                .setAction(ListenService.ACTION_START));
        running = true;
        p.edit().putBoolean("running", true).apply();
        render();
    }

    private void stop() {
        startService(new Intent(this, ListenService.class)
                .setAction(ListenService.ACTION_STOP));
        running = false;
        p.edit().putBoolean("running", false).apply();
        render();
    }

    private static int parseInt(String s, int fallback) {
        try {
            return Integer.parseInt(s.trim());
        } catch (Exception e) {
            return fallback;
        }
    }

    private void render() {
        toggle.setText(running ? "Opreste" : "Porneste");
    }
}
