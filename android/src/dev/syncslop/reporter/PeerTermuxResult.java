package dev.syncslop.reporter;
import android.content.*;
import android.os.Bundle;
import org.json.JSONObject;
import java.lang.ref.WeakReference;

public class PeerTermuxResult extends BroadcastReceiver {
 static WeakReference<MainActivity> foreground=new WeakReference<>(null);
 @Override public void onReceive(Context context,Intent intent){
  Bundle value=intent.getBundleExtra("result");if(value==null)return;
  SharedPreferences prefs=ReportService.prefs(context);
  prefs.edit().putLong("peer_running_until",0).apply();
  try{
   if(value.getInt("exitCode",-1)!=0||value.getInt("err",-1)!=-1){SharedPreferences.Editor edit=prefs.edit().putBoolean("peer_install_pending",false).putString("peer_status",TermuxResult.commandFailure(value)+". Return to Syncslop and retry Install standalone sync. Use More controls → Repair Termux access if permission is blocked.");if(value.getInt("err",-1)!=-1)edit.putBoolean("peer_access_recheck",true);edit.apply();return;}
   if("prepare".equals(intent.getStringExtra("peer_action"))){PeerTermuxAccess.send(context,"bootstrap");return;}
   if("prerequisites".equals(intent.getStringExtra("peer_action"))){prefs.edit().putString("peer_status","Python and OpenSSL installed. Tap Install standalone peer.").apply();return;}
   String stdout=value.getString("stdout","");if(stdout.length()>256*1024)throw new IllegalArgumentException();
   JSONObject report=new JSONObject(stdout);
   String error=report.optString("peer_error","");
   if(!error.isEmpty()){
    if(!error.matches("[A-Za-z]{1,50}"))error="Exception";
    String reason=report.optString("peer_reason","setup"),message="Sync setup could not finish.";
    if(reason.equals("empty_folder"))message="Choose a new empty data folder. Existing worker folders stay in place.";
    if(reason.equals("storage_permission"))message="Termux cannot write to that folder. Allow its storage permission in Android settings or choose another folder.";
    if(reason.equals("signed_release"))message="This peer package could not be verified. Install a trusted signed Syncslop release.";
    if(reason.equals("update_channel"))message="Select a valid HTTPS signed update channel in More controls.";
    String file=report.optString("peer_error_file","");
    int line=Math.max(0,Math.min(100000,report.optInt("peer_error_line",0)));
    if(!file.matches("peer_[a-z_]{1,32}\\.py|network_setup\\.py"))file="";
    message+=" ("+error+(file.isEmpty()||line==0?"":" at "+file+":"+line)+")";
    String runtime=report.optString("peer_runtime_error","");
    String runtimeFile=report.optString("peer_runtime_file","");
    int runtimeLine=Math.max(0,Math.min(100000,report.optInt("peer_runtime_line",0)));
    if(!runtimeFile.matches("peer_[a-z_]{1,32}\\.py|network_setup\\.py"))runtimeFile="";
    if(runtime.matches("SyntaxError|IndentationError|ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError|JSONDecodeError|ValueError|TypeError|KeyError|AttributeError|NotImplementedError|OSError|TimeoutError|RuntimeError|UnsafePath|StaleFile|LockBusy|PeerError|InstallError|Exception"))message+=" ["+runtime+(runtimeFile.isEmpty()||runtimeLine==0?"":" at "+runtimeFile+":"+runtimeLine)+"]";
    prefs.edit().putBoolean("peer_install_pending",false).putString("peer_status",message).apply();return;
   }
   JSONObject result=report.getJSONObject("peer_result");
   if("bootstrap".equals(report.optString("action"))){
    prefs.edit().putBoolean("peer_enabled",true).putBoolean("peer_install_pending",false).apply();
    // Existing reporter settings/services and worker state are independent.
    if(foreground.get()!=null){PeerTermuxAccess.send(context,"open");return;}
    prefs.edit().putString("peer_status","Standalone sync installed. Return to Syncslop and tap Open local page.").apply();return;
   }
   if("open_local_page".equals(result.optString("action"))){
    String url=result.getString("url");
    if(!url.matches("http://127\\.0\\.0\\.1:[0-9]{1,5}/?#ticket=[a-f0-9]{64}"))throw new IllegalArgumentException();
    MainActivity activity=foreground.get();
    if(activity!=null)activity.runOnUiThread(()->activity.openPeerPage(url));
    else prefs.edit().putString("peer_status","Return to Syncslop and tap Open local page.").apply();
    return; // Browser tickets are never saved in preferences or logs.
   }
   String status="Peer operation finished";
   if(result.has("running"))status=result.optBoolean("running")?"Standalone peer running":"Standalone peer stopped";
   if(result.optBoolean("accepted"))status="Signed peer update accepted. Open the local page after restart.";
   if(result.has("update_available"))status=result.optBoolean("update_available")?"Verified peer update available":"No newer signed peer update";
   prefs.edit().putString("peer_status",status).apply();
  }catch(Exception error){prefs.edit().putBoolean("peer_install_pending",false).putString("peer_status","Sync setup could not finish ("+error.getClass().getSimpleName()+"). Return to Syncslop and retry Install standalone sync.").apply();}
 }
}
