package dev.syncslop.reporter;
import android.app.Activity;
import android.os.Bundle;
/** The notification's Send clipboard action. A transparent, focused activity runs the same flow as the dock button. */
public class ClipboardSendActivity extends Activity {
 private boolean started;
 private boolean dark;
 @Override protected void attachBaseContext(android.content.Context base){super.attachBaseContext(AppLanguage.localized(base));}
 @Override public void onCreate(Bundle state){
  super.onCreate(state);
  dark=AppAppearance.Theme.read(ReportService.prefs(this))==AppAppearance.Theme.DARK
    ||AppAppearance.Theme.read(ReportService.prefs(this))==AppAppearance.Theme.SYSTEM
    &&(getResources().getConfiguration().uiMode&android.content.res.Configuration.UI_MODE_NIGHT_MASK)==android.content.res.Configuration.UI_MODE_NIGHT_YES;
 }
 // Android 10+ only lets the focused app read the clipboard, so the flow starts on focus.
 @Override public void onWindowFocusChanged(boolean focus){
  super.onWindowFocusChanged(focus);
  if(focus&&!started){started=true;QuickClipboard.start(this,dark,null,this::finish);}
 }
}
