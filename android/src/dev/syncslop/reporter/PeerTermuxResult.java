package dev.syncslop.reporter;
import android.content.*;
import android.os.Bundle;
import org.json.JSONObject;
import java.lang.ref.WeakReference;

public class PeerTermuxResult extends BroadcastReceiver {
 static WeakReference<MainActivity> foreground=new WeakReference<>(null);
 @Override public void onReceive(Context context,Intent intent){
  synchronized(PeerTermuxAccess.class){receive(context,intent);}
  // Nobody is looking when a start after a restart or an app update fails.
  if("start".equals(intent.getStringExtra("peer_action"))&&foreground.get()==null
    &&ReportService.prefs(context).getBoolean("peer_overview_failed",false))SyncNotice.show(context);
 }
 private void receive(Context context,Intent intent){
  Bundle value=intent.getBundleExtra("result");if(value==null)return;
  SharedPreferences prefs=ReportService.prefs(context);
  String requested=intent.getStringExtra("peer_action");
  PeerTermuxAccess.expire(prefs);
  String attempt=intent.getStringExtra("peer_attempt");
  if(attempt==null||!attempt.equals(prefs.getString("peer_attempt",""))||!requested.equals(prefs.getString("peer_active_action","")))return;
  boolean overview="status".equals(requested);
  boolean starting="start".equals(requested)||(("bootstrap".equals(requested)||"prepare".equals(requested))&&prefs.getBoolean("peer_enabled",false));
  SharedPreferences.Editor completed=prefs.edit().putLong("peer_elapsed_until",0).remove("peer_active_action").remove("peer_attempt");
  completed.apply();
  if("native".equals(requested)){
   JSONObject result=null;
   try{
    String output=value.getString("stdout","");
    if(value.getInt("exitCode",-1)==0&&value.getInt("err",-1)==-1&&output.length()<32768){
     JSONObject report=new JSONObject(output);
     if("native".equals(report.optString("action")))result=report.optJSONObject("peer_result");
    }
   }catch(Exception ignored){}
   prefs.edit().putString("peer_native_receipt",result==null?"{}":result.toString()).apply();
   return;
  }
  try{
   if(value.getInt("exitCode",-1)!=0||value.getInt("err",-1)!=-1){
    if(overview||starting)prefs.edit().putBoolean("peer_overview_failed",true).apply();
    if(overview)return;
    if(("prepare".equals(requested)||"prerequisites".equals(requested))&&value.getInt("err",-1)==-1){
     int code=value.getInt("exitCode",-1);
     SharedPreferences.Editor failure=prefs.edit();
     PeerTermuxAccess.setupFailure(prefs,failure,
       code==75?"Termux setup is already running. Wait for it to finish before retrying.":
       code==76||code==137?"Installation interrupted. Use Setup help to finish configuring Termux packages, then retry.":
       code==124?PeerTermuxAccess.TIMEOUT:
       "Python or OpenSSL could not be prepared. Check your internet connection and retry, or use Setup help to check the Termux repository.");
     failure.apply();
     return;
    }
    if(starting)prefs.edit().putString("peer_start_error",TermuxResult.commandFailure(value)).apply();
    SharedPreferences.Editor edit=prefs.edit().putBoolean("peer_install_pending",false).putString("peer_status",TermuxResult.commandFailure(value)+". Return to Syncslop and try Allow and set up again. Use Settings → Advanced device controls → Repair Termux access if permission is blocked.");if(value.getInt("err",-1)!=-1)edit.putBoolean("peer_access_recheck",true);edit.apply();return;}
   if("prepare".equals(intent.getStringExtra("peer_action"))){PeerTermuxAccess.send(context,"bootstrap");return;}
   if("prerequisites".equals(intent.getStringExtra("peer_action"))){prefs.edit().putString("peer_status","Python and OpenSSL installed. Tap Install standalone peer.").apply();return;}
   String stdout=value.getString("stdout","");if(stdout.length()>256*1024)throw new IllegalArgumentException();
   JSONObject report=new JSONObject(stdout);
   String error=report.optString("peer_error","");
   if(!error.isEmpty()){
    if(overview||starting)prefs.edit().putBoolean("peer_overview_failed",true).apply();
    if(overview)return;

    if(!error.matches("[A-Za-z]{1,50}"))error="Exception";
    String reason=report.optString("peer_reason","setup"),message="Sync setup could not finish.";
    if(reason.equals("empty_folder"))message="Choose a new empty data folder. Existing worker folders stay in place.";
    if(reason.equals("storage_permission"))message="Termux cannot write to that folder. Allow its storage permission in Android settings or choose another folder.";
    if(reason.equals("signed_release"))message="This peer package could not be verified. Install a trusted signed Syncslop release.";
    if(reason.equals("update_channel"))message="Select a valid HTTPS signed update channel in Settings.";
    if(starting)prefs.edit().putString("peer_start_error",message).apply();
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
   String action=report.optString("action");
   if("open".equals(requested) && "open".equals(action)){
    MainActivity activity=foreground.get();
    String url=result.optString("url","");
    if(activity!=null && "open_local_page".equals(result.optString("action"))
      && url.matches("http://127\\.0\\.0\\.1:[0-9]{1,5}/?#ticket=[0-9a-f]{64}"))
     activity.runOnUiThread(()->activity.openPeerPage(url));
    return;
   }
   if(overview){
    if(!"status".equals(action))throw new IllegalArgumentException();
    // The installer projects the snapshot to display labels and counts.
    JSONObject safe=new JSONObject().put("title",result.getString("title"))
        .put("detail",result.getString("detail")).put("tone",result.getString("tone"));
    if(result.optBoolean("storage_blocked"))safe.put("storage_blocked",true);
    if(result.optBoolean("review_changes"))safe.put("review_changes",true);
    if(result.optBoolean("stopped"))safe.put("stopped",true);
    if(result.optBoolean("can_add_folder"))safe.put("can_add_folder",true);
    if(result.optBoolean("needs_network"))safe.put("needs_network",true);
    if(result.optInt("engine_version")>0)safe.put("engine_version",result.getInt("engine_version"));
    if(result.optJSONObject("activity")!=null)safe.put("activity",result.getJSONObject("activity"));
    if(result.has("folders"))safe.put("folders",result.getJSONArray("folders")).put("folder_count",result.getInt("folder_count"));
    if(result.has("devices"))safe.put("devices",result.getJSONArray("devices")).put("device_count",result.getInt("device_count"));
    prefs.edit().putString("peer_overview",safe.toString()).putBoolean("peer_overview_failed",false).remove("peer_access_recheck").remove("peer_start_error")
        .putLong("peer_overview_at",System.currentTimeMillis()).apply();
    return;
   }
   if("bundle_status".equals(action)){
    String status="Installed engine "+result.optInt("current_version")+"; bundled engine "+result.optInt("bundled_version")+". ";
    status+=result.optBoolean("update_available")?"Matching signed engine ready. Tap Install bundled engine to update.":result.optBoolean("engine_matches_apk")?"Engine matches this app.":"Installed engine is ahead, or was explicitly restored. No downgrade is applied.";
    prefs.edit().putString("peer_status",status).apply();
    if(result.optBoolean("update_available")&&prefs.getBoolean("peer_auto_update",false))PeerTermuxAccess.send(context,"bundle_update");
    return;
   }
   if("resume_update".equals(action)){
    String phase=result.optString("phase");
    String status="Engine update: "+phase+". ";
    if("complete".equals(phase))status+="Engine updated. Saved work resumes.";
    else if("failed".equals(phase)||"not_found".equals(phase))status+="Previous engine and saved work retained. Tap Install bundled engine to retry.";
    else if("waiting_stop".equals(phase))status+="Stop sync, then tap Install bundled engine / retry.";
    else status+="Waiting for a safe transfer boundary. Return here to resume after interruption.";
    SharedPreferences.Editor edit=prefs.edit().putString("peer_status",status);
    if("complete".equals(phase)||"failed".equals(phase)||"not_found".equals(phase))edit.remove("peer_update_request");
    edit.apply();return;
   }
   if("bundle_update".equals(action)&&!result.optBoolean("accepted"))prefs.edit().remove("peer_update_request").apply();
   if("bootstrap".equals(report.optString("action"))){
    prefs.edit().putBoolean("peer_enabled",true).putBoolean("peer_install_pending",false).remove("peer_overview_failed").remove("peer_start_error").apply();
    // Existing reporter settings/services and worker state are independent.
    prefs.edit().putString("peer_status","Phone ready. Return to Syncslop to continue setup.").apply();
    PeerTermuxAccess.keep(context);return;
   }
   String status="Peer operation finished";
   if(result.has("running"))status=result.optBoolean("running")?"Standalone peer running":"Standalone peer stopped";
   if(result.optBoolean("accepted"))status="Signed engine update accepted. Current transfers finish first. Return here to check or resume.";
   if(result.has("update_available"))status=result.optBoolean("update_available")?"Verified peer update available":"No newer signed peer update";
   SharedPreferences.Editor edit=prefs.edit().putString("peer_status",status);
   if("stop".equals(action)||"start".equals(action))edit.remove("peer_overview").remove("peer_overview_at").remove("peer_overview_failed").remove("peer_start_error");
   edit.apply();
   if("start".equals(action)){SyncNotice.clear(context);PeerTermuxAccess.keep(context);}
  }catch(Exception error){if(overview||starting)prefs.edit().putBoolean("peer_overview_failed",true).apply();
    if(overview)return;
    if(starting)prefs.edit().putString("peer_start_error","Sync setup could not finish.").apply();
    prefs.edit().putBoolean("peer_install_pending",false).putString("peer_status","Sync setup could not finish ("+error.getClass().getSimpleName()+"). Return to Syncslop and try Allow and set up again.").apply();}
 }
}
