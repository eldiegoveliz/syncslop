package dev.syncslop.reporter;

import android.app.Activity;
import android.content.*;
import android.os.*;
import android.widget.Toast;
import org.json.*;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.*;

/** Short-lived text exchange, independent of file sync and resource sampling. */
final class ClipboardSync {
 static final ScheduledExecutorService executor=Executors.newSingleThreadScheduledExecutor();
 private static final Handler main=new Handler(Looper.getMainLooper());
 private static String after="";
 private static JSONObject pending;
 private static long pendingAt;
 private static boolean wasEnabled;
 static boolean enabled(Context c){return ReportService.prefs(c).getBoolean("clipboard_enabled",false);}
 static void status(Context c,String text){
  if(!text.equals(ReportService.prefs(c).getString("clipboard_status","")))
   ReportService.prefs(c).edit().putString("clipboard_status",text).apply();
 }
 static void sendFrom(Activity activity){
  if(!enabled(activity)){Toast.makeText(activity,"Turn on Shared clipboard first",Toast.LENGTH_SHORT).show();return;}
  if(!activity.hasWindowFocus()){Toast.makeText(activity,"Open Syncslop to send the clipboard",Toast.LENGTH_SHORT).show();return;}
  ClipboardManager cm=(ClipboardManager)activity.getSystemService(Context.CLIPBOARD_SERVICE);
  ClipData clip=cm.getPrimaryClip();
  if(clip==null||clip.getItemCount()==0||clip.getItemAt(0).getText()==null){Toast.makeText(activity,"Copy some text first",Toast.LENGTH_SHORT).show();return;}
  send(activity,clip.getItemAt(0).getText().toString());
 }
 static void send(Context context,String text){
  Context c=context.getApplicationContext();
  if(text==null||text.isEmpty()||text.indexOf('\0')>=0||text.getBytes(StandardCharsets.UTF_8).length>8192){
   Toast.makeText(context,"Send text up to 8 KiB",Toast.LENGTH_SHORT).show();return;
  }
  if(!enabled(c)){Toast.makeText(context,"Turn on Shared clipboard first",Toast.LENGTH_SHORT).show();return;}
  executor.execute(()->{
   try{
    pending=new JSONObject().put("id",UUID.randomUUID().toString().replace("-","")).put("text",text);
    pendingAt=SystemClock.elapsedRealtime();tick(c);
   }catch(Exception e){status(c,"Clipboard waiting for connection");}
  });
 }
 static void tick(Context c){
  boolean on=enabled(c)&&ReportService.prefs(c).getBoolean("enabled",false);
  if(!on&&!wasEnabled){pending=null;return;}
  wasEnabled=on;
  if(!on){pending=null;}
  if(pending!=null&&SystemClock.elapsedRealtime()-pendingAt>=120000)pending=null;
  try{
   JSONObject request=new JSONObject().put("enabled",on).put("after",after);
   if(pending!=null)request.put("publish",pending);
   JSONObject result=Net.post(ReportService.prefs(c).getString("server",""),"/api/clipboard",request,ReportService.prefs(c).getString("token",null));
   boolean sent=result.optBoolean("accepted",false);
   if(sent)pending=null;
   if(!on){status(c,"Clipboard sharing is off");return;}
   JSONObject item=result.optJSONObject("item");
   if(item!=null){
    String text=item.getString("text");
    if(text.isEmpty()||text.indexOf('\0')>=0||text.getBytes(StandardCharsets.UTF_8).length>8192)throw new Exception("Invalid text");
    CountDownLatch applied=new CountDownLatch(1);
    java.util.concurrent.atomic.AtomicBoolean success=new java.util.concurrent.atomic.AtomicBoolean(false);
    main.post(()->{
     try{
      if(enabled(c)&&ReportService.prefs(c).getBoolean("enabled",false)){
       ((ClipboardManager)c.getSystemService(Context.CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("Syncslop",text));
       success.set(true);
      }
     }finally{applied.countDown();}
    });
    if(!applied.await(2,TimeUnit.SECONDS)||!success.get())throw new Exception("Clipboard unavailable");
    after=item.getString("id");status(c,"Copied from laptop — ready to paste");
   }else if(sent)status(c,"Clipboard sent to laptop");
   else if(!result.optBoolean("peer_enabled"))status(c,"Waiting for laptop clipboard connection");
   else if(!ReportService.prefs(c).getString("clipboard_status","").startsWith("Copied from")&&!ReportService.prefs(c).getString("clipboard_status","").equals("Clipboard sent to laptop"))status(c,"Clipboard connected");
  }catch(Exception e){status(c,"Clipboard waiting for connection");}
 }
}
