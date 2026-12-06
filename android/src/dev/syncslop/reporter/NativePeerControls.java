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
            notice(activity.getString(R.string.restore_sync_access));
            return;
        }
        if (pending() || activity.peerBusy()) {
            notice(activity.getString(R.string.syncslop_finishing_check));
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
            notice(AppText.status(activity, result.optString("message", activity.getString(R.string.engine_unreachable_retry))));
            return;
        }
        refreshOverview = true;
        switch (operation) {
            case "network":
                pairingOptions();
                break;
            case "invite":
                showCode(activity.getString(R.string.invitation_code), result.optString("code"), result.optLong("expires"),
                        activity.getString(R.string.paste_invitation_on_pc));
                break;
            case "join":
                showCode(activity.getString(R.string.reply_code), result.optString("reply"), 0,
                        activity.getString(R.string.paste_reply_on_pc));
                break;
            case "confirm":
                notice(activity.getString(R.string.computer_paired));
                activity.showPeerScreen("folders");
                break;
            case "retry":
                notice(result.optBoolean("engine_ready") ? activity.getString(R.string.storage_ready) : activity.getString(R.string.still_waiting_folder));
                break;
            case "folder":
                prefs.edit().putBoolean("peer_guide_pending", false).apply();
                notice(activity.getString(R.string.folder_added));
                break;
        }
    }

    void pairing(boolean needsNetwork) {
        if (needsNetwork) {
            new AlertDialog.Builder(activity).setTitle(activity.getString(R.string.connect_wifi))
                    .setMessage(activity.getString(R.string.same_wifi))
                    .setPositiveButton(activity.getString(R.string.use_wifi), (dialog, which) -> run("network", new JSONObject()))
                    .setNegativeButton(activity.getString(R.string.cancel), null).show();
        } else pairingOptions();
    }

    private void pairingOptions() {
        String[] steps = {activity.getString(R.string.enter_computer_invitation), activity.getString(R.string.show_computer_invitation), activity.getString(R.string.enter_computer_reply)};
        if (hasPairingCode()) steps = new String[]{steps[0], steps[1], steps[2], activity.getString(R.string.show_my_code)};
        new AlertDialog.Builder(activity).setTitle(activity.getString(R.string.connect_computer)).setItems(steps, (dialog, which) -> {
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
        input.setHint(invitation ? activity.getString(R.string.paste_invitation) : activity.getString(R.string.paste_reply));
        input.setFilters(new InputFilter[]{new InputFilter.LengthFilter(16000)});
        new AlertDialog.Builder(activity).setTitle(invitation ? activity.getString(R.string.invitation_from_computer) : activity.getString(R.string.reply_from_computer))
                .setView(input).setPositiveButton(activity.getString(R.string.continue_label), (dialog, which) -> {
                    String code = input.getText().toString().trim();
                    if (code.startsWith("syncslop1:")) run(invitation ? "join" : "confirm", fields("code", code));
                    else notice(activity.getString(R.string.paste_full_code));
                }).setNegativeButton(activity.getString(R.string.cancel), null).show();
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
                .setPositiveButton(activity.getString(R.string.copy_code), (dialog, which) -> {
                    ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
                    clipboard.setPrimaryClip(ClipData.newPlainText(activity.getString(R.string.pairing_code), code));
                    notice(activity.getString(R.string.code_copied));
                }).setNegativeButton(activity.getString(R.string.close), null).show();
    }

    void addFolder() {
        if (prefs.getBoolean("peer_guide_pending", false)) chooseFolder(prefs.getString("peer_setup_mode", "sync"));
        else new AlertDialog.Builder(activity).setTitle(activity.getString(R.string.choose_folder_mode))
                .setItems(new String[]{activity.getString(R.string.full_sync), activity.getString(R.string.vault_backup)}, (dialog, which) -> chooseFolder(which == 0 ? "sync" : "vault")).show();
    }

    private void chooseFolder(String mode) {
        prefs.edit().putString("peer_native_folder_mode", mode).apply();
        Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI,
                DocumentsContract.buildDocumentUri("com.android.externalstorage.documents", "primary:"));
        try {
            activity.startActivityForResult(picker, CHOOSE_FOLDER);
        } catch (android.content.ActivityNotFoundException error) {
            notice(activity.getString(R.string.folder_picker_unavailable));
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
                .setMessage(activity.getString(R.string.use_same_shared_name))
                .setView(name).setPositiveButton(activity.getString(R.string.continue_label), (dialog, which) -> {
                    String shared = name.getText().toString().trim();
                    if (!shared.matches("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")) {
                        notice(activity.getString(R.string.shared_name_rules));
                        return;
                    }
                    if ("vault".equals(mode)) chooseVault(path, shared);
                    else run("folder", fields("id", shared, "root", path, "mode", mode, "archive_targets", new JSONArray()));
                }).setNegativeButton(activity.getString(R.string.cancel), null).show();
    }

    private void chooseVault(String path, String id) {
        JSONArray devices = json(prefs.getString("peer_overview", "{}")).optJSONArray("devices");
        if (devices == null || devices.length() == 0) {
            notice(activity.getString(R.string.connect_backup_computer));
            activity.showPeerScreen("devices");
            return;
        }
        String[] names = new String[devices.length()];
        for (int i = 0; i < names.length; i++) names[i] = devices.optJSONObject(i).optString("name");
        new AlertDialog.Builder(activity).setTitle(activity.getString(R.string.choose_backup_computer)).setItems(names, (dialog, which) -> {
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
