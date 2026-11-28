package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.provider.DocumentsContract;
import android.text.InputFilter;
import android.widget.EditText;
import android.widget.Toast;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.io.File;
import java.util.Locale;
import java.util.UUID;

final class NativePeerControls {
    static final int CHOOSE_FOLDER = 14;
    private final MainActivity activity;
    private final SharedPreferences prefs;
    private String pairingCode = "", pairingTitle = "", pairingNext = "";
    private long pairingExpiry;
    private boolean refreshOverview;

    NativePeerControls(MainActivity activity, SharedPreferences prefs) {
        this.activity = activity;
        this.prefs = prefs;
    }

    boolean pending() { return prefs.contains("peer_native_id"); }

    void run(String operation, JSONObject args) {
        if (!activity.canCheckPeerStatus()) {
            notice("Open Settings to restore access to the sync engine.");
            return;
        }
        if (pending() || activity.peerBusy()) {
            notice("Syncslop is finishing a check. Try again in a moment.");
            return;
        }
        String id = UUID.randomUUID().toString().replace("-", "");
        prefs.edit().putString("peer_native_id", id).putString("peer_native_op", operation).apply();
        activity.sendNative(operation, id, args);
    }

    void poll() {
        if (activity.peerBusy()) return;
        if (pending()) {
            activity.sendNative("poll", prefs.getString("peer_native_id", ""), new JSONObject());
        } else if (refreshOverview) {
            refreshOverview = false;
            activity.checkPeerStatus(false);
        }
    }

    void received() {
        String receipt = prefs.getString("peer_native_receipt", "");
        if (receipt.isEmpty()) return;
        prefs.edit().remove("peer_native_receipt").apply();
        JSONObject result = json(receipt);
        if ("pending".equals(result.optString("state"))) return;
        String operation = prefs.getString("peer_native_op", "");
        prefs.edit().remove("peer_native_id").remove("peer_native_op").apply();
        if (!"done".equals(result.optString("state"))) {
            notice(result.optString("message", "Couldn’t reach the sync engine. Try again."));
            return;
        }
        refreshOverview = true;
        switch (operation) {
            case "network":
                pairingOptions();
                break;
            case "invite":
                showCode("Invitation code", result.optString("code"), result.optLong("expires"),
                        "On your computer, open Connect devices and paste this invitation.");
                break;
            case "join":
                showCode("Reply code", result.optString("reply"), 0,
                        "On your computer, paste this under Confirm pairing.");
                break;
            case "confirm":
                notice("Computer paired. Choose a folder next.");
                activity.showPeerScreen("folders");
                break;
            case "retry":
                notice(result.optBoolean("engine_ready") ? "Storage is ready." : "Still waiting for your saved folder.");
                break;
            case "folder":
                prefs.edit().putBoolean("peer_guide_pending", false).apply();
                notice("Folder added. Check its status in Folders.");
                break;
        }
    }

    void pairing(boolean needsNetwork) {
        if (needsNetwork) {
            new AlertDialog.Builder(activity).setTitle("Connect over Wi-Fi")
                    .setMessage("Join the same Wi-Fi on your phone and computer.")
                    .setPositiveButton("Use this Wi-Fi", (dialog, which) -> run("network", new JSONObject()))
                    .setNegativeButton("Cancel", null).show();
        } else pairingOptions();
    }

    private void pairingOptions() {
        String[] steps = {"Enter an invitation from your computer", "Show an invitation for your computer", "Enter a reply from your computer"};
        if (hasPairingCode()) steps = new String[]{steps[0], steps[1], steps[2], "Show my current code"};
        new AlertDialog.Builder(activity).setTitle("Connect a computer").setItems(steps, (dialog, which) -> {
            if (which == 1) run("invite", new JSONObject());
            else if (which == 3) pairingDialog();
            else enterCode(which == 0);
        }).show();
    }

    private boolean hasPairingCode() {
        return !pairingCode.isEmpty() && (pairingExpiry == 0 || pairingExpiry > System.currentTimeMillis() / 1000);
    }

    private void enterCode(boolean invitation) {
        EditText input = new EditText(activity);
        input.setHint(invitation ? "Paste invitation code" : "Paste reply code");
        input.setFilters(new InputFilter[]{new InputFilter.LengthFilter(16000)});
        new AlertDialog.Builder(activity).setTitle(invitation ? "Invitation from your computer" : "Reply from your computer")
                .setView(input).setPositiveButton("Continue", (dialog, which) -> {
                    String code = input.getText().toString().trim();
                    if (code.startsWith("syncslop1:")) run(invitation ? "join" : "confirm", fields("code", code));
                    else notice("Paste the full code from Syncslop on your computer.");
                }).setNegativeButton("Cancel", null).show();
    }

    private void showCode(String title, String code, long expiry, String next) {
        if (code.isEmpty()) return;
        pairingCode = code;
        pairingTitle = title;
        pairingNext = next;
        pairingExpiry = expiry;
        pairingDialog();
    }

    private void pairingDialog() {
        String code = pairingCode;
        new AlertDialog.Builder(activity).setTitle(pairingTitle).setMessage(pairingNext)
                .setPositiveButton("Copy code", (dialog, which) -> {
                    ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
                    clipboard.setPrimaryClip(ClipData.newPlainText("Syncslop pairing code", code));
                    notice("Code copied.");
                }).setNegativeButton("Close", null).show();
    }

    void addFolder() {
        if (prefs.getBoolean("peer_guide_pending", false)) chooseFolder(prefs.getString("peer_setup_mode", "sync"));
        else new AlertDialog.Builder(activity).setTitle("How should this folder work?")
                .setItems(new String[]{"Full sync", "Vault backup"}, (dialog, which) -> chooseFolder(which == 0 ? "sync" : "vault")).show();
    }

    private void chooseFolder(String mode) {
        prefs.edit().putString("peer_native_folder_mode", mode).apply();
        Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI,
                DocumentsContract.buildDocumentUri("com.android.externalstorage.documents", "primary:"));
        try {
            activity.startActivityForResult(picker, CHOOSE_FOLDER);
        } catch (android.content.ActivityNotFoundException error) {
            notice("Android’s folder picker is unavailable.");
        }
    }

    void folderChosen(String path) {
        String basename = new File(path).getName();
        String id = basename.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9_.-]+", "-").replaceFirst("^[^a-z0-9]+", "");
        EditText name = new EditText(activity);
        name.setSingleLine();
        name.setFilters(new InputFilter[]{new InputFilter.LengthFilter(128)});
        name.setText(id);
        String mode = prefs.getString("peer_native_folder_mode", "sync");
        new AlertDialog.Builder(activity).setTitle(basename)
                .setMessage("Use the same shared name on your computer.")
                .setView(name).setPositiveButton("Continue", (dialog, which) -> {
                    String shared = name.getText().toString().trim();
                    if (!shared.matches("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")) {
                        notice("Use letters, numbers, or dashes for the shared name.");
                        return;
                    }
                    if ("vault".equals(mode)) chooseVault(path, shared);
                    else run("folder", fields("id", shared, "root", path, "mode", mode, "archive_targets", new JSONArray()));
                }).setNegativeButton("Cancel", null).show();
    }

    private void chooseVault(String path, String id) {
        JSONArray devices = json(prefs.getString("peer_overview", "{}")).optJSONArray("devices");
        if (devices == null || devices.length() == 0) {
            notice("Connect the computer that will keep your backup first.");
            activity.showPeerScreen("devices");
            return;
        }
        String[] names = new String[devices.length()];
        for (int i = 0; i < names.length; i++) names[i] = devices.optJSONObject(i).optString("name");
        new AlertDialog.Builder(activity).setTitle("Which computer keeps the backup?").setItems(names, (dialog, which) -> {
            String target = devices.optJSONObject(which).optString("id");
            run("folder", fields("id", id, "root", path, "mode", "vault", "archive_targets", new JSONArray().put(target)));
        }).show();
    }

    private void notice(String text) {
        Toast.makeText(activity, text, Toast.LENGTH_LONG).show();
    }

    static JSONObject json(String text) {
        try { return new JSONObject(text); }
        catch (JSONException error) { return new JSONObject(); }
    }

    static JSONObject fields(Object... values) {
        JSONObject json = new JSONObject();
        try {
            for (int i = 0; i < values.length; i += 2) json.put((String) values[i], values[i + 1]);
        } catch (JSONException error) {
            throw new IllegalArgumentException(error);
        }
        return json;
    }
}
