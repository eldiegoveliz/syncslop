package dev.syncslop.reporter;
import android.content.*;
public class BootReceiver extends BroadcastReceiver {
 @Override public void onReceive(Context context,Intent intent){
  if((Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())||Intent.ACTION_MY_PACKAGE_REPLACED.equals(intent.getAction()))&&ReportService.prefs(context).getBoolean("enabled",false)){
   try{context.startForegroundService(new Intent(context,ReportService.class));}
   catch(RuntimeException error){ReportService.prefs(context).edit().putString("status","Open the reporter to resume after reboot.").apply();}
  }
 }
}
