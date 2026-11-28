package dev.syncslop.reporter;
import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;
/** A user-tapped notification opens a focused activity before reading Android's clipboard. */
public class ClipboardSendActivity extends Activity {
 private boolean sent;
 @Override public void onCreate(Bundle state){super.onCreate(state);TextView text=new TextView(this);text.setText("Sending clipboard…");text.setPadding(32,32,32,32);setContentView(text);}
 @Override public void onWindowFocusChanged(boolean focus){super.onWindowFocusChanged(focus);if(focus&&!sent){sent=true;ClipboardSync.sendFrom(this);finish();}}
}
