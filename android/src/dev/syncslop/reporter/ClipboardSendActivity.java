package dev.syncslop.reporter;
import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;
/** A user-tapped notification opens a focused activity before reading Android's clipboard. */
public class ClipboardSendActivity extends Activity {
 private boolean sent;
 @Override protected void attachBaseContext(android.content.Context base){super.attachBaseContext(AppLanguage.localized(base));}
 @Override public void onCreate(Bundle state){AppAppearance appearance=new AppAppearance(this,ReportService.prefs(this));setTheme(getResources().getIdentifier(appearance.dark?"SyncslopDialogDark":"SyncslopDialogLight","style",getPackageName()));super.onCreate(state);TextView text=new TextView(this);text.setText(getString(R.string.sending_clipboard));text.setTextColor(appearance.ink);text.setBackgroundColor(appearance.paper);text.setTextSize(16);int padding=Math.round(24*getResources().getDisplayMetrics().density);text.setPadding(padding,padding,padding,padding);setContentView(text);}
 @Override public void onWindowFocusChanged(boolean focus){super.onWindowFocusChanged(focus);if(focus&&!sent){sent=true;ClipboardSync.sendFrom(this);finish();}}
}
