package dev.syncslop.reporter;
import android.content.*;
public class BootReceiver extends BroadcastReceiver {
 @Override public void onReceive(Context context,Intent intent){
  if(Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())){
   SharedPreferences prefs=ReportService.prefs(context);
   // No previous Termux command can still be running after a reboot.
   prefs.edit().remove("peer_elapsed_until").remove("peer_native_id").remove("peer_native_op").remove("peer_overview_at").remove("peer_overview").apply();
   PeerTermuxAccess.expire(prefs);
   WorkerTermuxInstall.rebooted(context);
  }
  if((Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())||Intent.ACTION_MY_PACKAGE_REPLACED.equals(intent.getAction()))){
   if(ReportService.prefs(context).getBoolean("peer_enabled",false)){
    try{PeerTermuxAccess.send(context,ReportService.prefs(context).getString("peer_update_request","").isEmpty()?"start":"resume_update");}catch(Exception error){ReportService.prefs(context).edit().putBoolean("peer_overview_failed",true).putString("peer_status","Open Syncslop to resume the standalone peer after reboot.").apply();}
   }
   // A new app version carries a new signed worker; a failure here waits for the next launch.
   if(Intent.ACTION_MY_PACKAGE_REPLACED.equals(intent.getAction()))
    try{WorkerTermuxInstall.maybe(context,false);}catch(RuntimeException error){}
   if(!ReportService.prefs(context).getBoolean("enabled",false))return;
   try{context.startForegroundService(new Intent(context,ReportService.class));}
   catch(RuntimeException error){ReportService.prefs(context).edit().putString("status","Open the reporter to resume after reboot.").apply();}
  }
 }
}
