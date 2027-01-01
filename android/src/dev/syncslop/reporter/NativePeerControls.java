package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.PersistableBundle;
import android.provider.DocumentsContract;
import android.text.InputFilter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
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
    private PairingCode sharedAfterNetwork;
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
            if ("network".equals(operation)) sharedAfterNetwork = null;
            notice(AppText.status(activity, result.optString("message", activity.getString(R.string.engine_unreachable_retry))));
            return;
        }
        refreshOverview = true;
        switch (operation) {
            case "network":
                if (sharedAfterNetwork != null) {
                    PairingCode code = sharedAfterNetwork;
                    sharedAfterNetwork = null;
                    if (code.expired()) notice(activity.getString(R.string.pairflow_expired));
                    else review(code, true);
                } else pairingOptions();
                break;
            case "invite":
                showCode(activity.getString(R.string.invitation_code), result.optString("code"),
                        activity.getString(R.string.paste_invitation_on_pc));
                break;
            case "join":
                if (result.optBoolean("delivered")) {
                    // Accepted there; Overview shows when both really connect.
                    pairingCode = "";
                    notice(activity.getString(R.string.pairflow_accepted));
                    activity.showPeerScreen("folders");
                    break;
                }
                showCode(activity.getString(R.string.reply_code), result.optString("reply"),
                        activity.getString(result.optBoolean("retrying") ? R.string.pairflow_unreachable : R.string.pairflow_return_reply));
                break;
            case "confirm":
                pairingCode = "";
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
        String[] steps = {activity.getString(R.string.pairflow_have_invitation), activity.getString(R.string.pairflow_create), activity.getString(R.string.pairflow_have_reply)};
        if (hasPairingCode()) steps = new String[]{steps[0], steps[1], steps[2], activity.getString(R.string.show_my_code)};
        new AlertDialog.Builder(activity).setTitle(R.string.pairflow_title).setItems(steps, (dialog, which) -> {
            if (which == 1) run("invite", new JSONObject());
            else if (which == 3) pairingDialog();
            else enterCode(which == 0);
        }).show();
    }

    private boolean hasPairingCode() {
        return !pairingCode.isEmpty() && pairingExpiry > System.currentTimeMillis() / 1000;
    }

    private void enterCode(boolean invitation) {
        LinearLayout content = new LinearLayout(activity);
        content.setOrientation(LinearLayout.VERTICAL);
        int padding = Math.round(20 * activity.getResources().getDisplayMetrics().density);
        content.setPadding(padding, 0, padding, 0);
        TextView hint = new TextView(activity);
        hint.setText(R.string.pairflow_paste_help);
        content.addView(hint);
        EditText input = new EditText(activity);
        input.setMaxLines(3);
        input.setHint(invitation ? activity.getString(R.string.paste_invitation) : activity.getString(R.string.paste_reply));
        input.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE | android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        input.setImportantForAutofill(android.view.View.IMPORTANT_FOR_AUTOFILL_NO);
        input.setFilters(new InputFilter[]{new InputFilter.LengthFilter(16000)});
        content.addView(input);
        android.widget.ScrollView scroll = new android.widget.ScrollView(activity);
        scroll.addView(content);
        AlertDialog dialog = new AlertDialog.Builder(activity).setTitle(invitation ? R.string.pairflow_have_invitation : R.string.pairflow_have_reply)
                .setView(scroll).setPositiveButton(R.string.pairflow_review, null)
                .setNeutralButton(R.string.pairflow_paste, null).setNegativeButton(R.string.cancel, null).create();
        dialog.setOnShowListener(visible -> {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(view -> {
                ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
                ClipData clip = clipboard.getPrimaryClip();
                CharSequence text = clip == null || clip.getItemCount() == 0 ? null : clip.getItemAt(0).getText();
                if (text == null || text.length() > 16000) input.setError(activity.getString(R.string.paste_full_code));
                else input.setText(text);
            });
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
                try {
                    PairingCode code = PairingCode.read(input.getText().toString());
                    if (!(invitation ? "invite" : "reply").equals(code.kind)) {
                        input.setError(activity.getString(R.string.pairflow_wrong_kind)); return;
                    }
                    if (code.expired()) { input.setError(activity.getString(R.string.pairflow_expired)); return; }
                    dialog.dismiss(); review(code);
                } catch (IllegalArgumentException invalid) { input.setError(activity.getString(R.string.paste_full_code)); }
            });
        });
        dialog.getWindow().setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        dialog.show();
    }

    void reviewShared(String text) {
        if (!prefs.getBoolean("peer_enabled", false)) {
            new AlertDialog.Builder(activity).setTitle(R.string.pairflow_title).setMessage(R.string.pairflow_setup_first)
                    .setPositiveButton(R.string.continue_label, (dialog, which) -> activity.showPeerScreen("install"))
                    .setNegativeButton(R.string.cancel, null).show();
            return;
        }
        try {
            PairingCode code = PairingCode.read(text);
            if (code.expired()) { notice(activity.getString(R.string.pairflow_expired)); return; }
            review(code);
        } catch (IllegalArgumentException invalid) { notice(activity.getString(R.string.paste_full_code)); }
    }

    private void review(PairingCode code) {
        review(code, false);
    }

    private void review(PairingCode code, boolean networkReady) {
        if (!networkReady && json(prefs.getString("peer_overview", "{}")).optBoolean("needs_network")) {
            new AlertDialog.Builder(activity).setTitle(R.string.connect_wifi).setMessage(R.string.same_wifi)
                    .setPositiveButton(R.string.use_wifi, (dialog, which) -> {
                        if (pending() || activity.peerBusy()) { notice(activity.getString(R.string.syncslop_finishing_check)); return; }
                        sharedAfterNetwork = code;
                        run("network", new JSONObject());
                    }).setNegativeButton(R.string.cancel, null).show();
            return;
        }
        boolean invitation = "invite".equals(code.kind);
        String name = code.name.isEmpty() ? activity.getString(R.string.pairflow_other_device) : code.name;
        String message = activity.getString(R.string.pairflow_review_device, name) + "\n\n"
                + activity.getString(invitation ? R.string.pairflow_review_invite : R.string.pairflow_review_reply);
        new AlertDialog.Builder(activity).setTitle(R.string.pairflow_review).setMessage(message)
                .setPositiveButton(invitation ? R.string.pairflow_create_reply : R.string.pairflow_finish, (dialog, which) -> {
                    if (code.expired()) notice(activity.getString(R.string.pairflow_expired));
                    else run(invitation ? "join" : "confirm", fields("code", code.text));
                }).setNegativeButton(R.string.cancel, null).show();
    }

    private void showCode(String title, String code, String next) {
        if (code.isEmpty()) return;
        pairingCode = code;
        pairingTitle = title;
        pairingNext = next;
        try { pairingExpiry = PairingCode.read(code).expires; }
        catch (IllegalArgumentException invalid) { pairingCode = ""; return; }
        pairingDialog();
    }

    private void pairingDialog() {
        if (!hasPairingCode()) { pairingCode = ""; notice(activity.getString(R.string.pairflow_expired)); return; }
        String code = pairingCode;
        AlertDialog dialog = new AlertDialog.Builder(activity).setTitle(pairingTitle)
                .setMessage(pairingNext + "\n\n" + activity.getString(R.string.pairflow_private))
                .setPositiveButton(R.string.pairflow_share, null)
                .setNeutralButton(activity.getString(R.string.copy_code), null)
                .setNegativeButton("invite".equals(PairingCode.read(code).kind) ? R.string.pairflow_have_reply : R.string.close,
                        (visible, which) -> { if ("invite".equals(PairingCode.read(code).kind)) enterCode(false); }).create();
        dialog.setOnShowListener(visible -> {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
                if (!hasPairingCode()) { dialog.dismiss(); notice(activity.getString(R.string.pairflow_expired)); return; }
                Intent share = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, code);
                // Share only the pairing payload. Never attach a local page URL,
                // browser login ticket, preferences or a clipboard relay request.
                try { activity.startActivity(Intent.createChooser(share, activity.getString(R.string.pairflow_share))); }
                catch (android.content.ActivityNotFoundException unavailable) { notice(activity.getString(R.string.pairflow_copy_instead)); }
            });
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(view -> {
                    if (!hasPairingCode()) { dialog.dismiss(); notice(activity.getString(R.string.pairflow_expired)); return; }
                    ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
                    ClipData clip = ClipData.newPlainText(activity.getString(R.string.pairing_code), code);
                    PersistableBundle sensitive = new PersistableBundle();
                    sensitive.putBoolean("android.content.extra.IS_SENSITIVE", true);
                    clip.getDescription().setExtras(sensitive);
                    clipboard.setPrimaryClip(clip);
                    notice(activity.getString(R.string.code_copied));
            });
        });
        dialog.show();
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
