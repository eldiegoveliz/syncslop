package dev.syncslop.reporter;
import android.content.*;
import android.os.Bundle;

public class WorkerInstallResult extends BroadcastReceiver {
 @Override public void onReceive(Context context,Intent intent){
  Bundle value=intent.getBundleExtra("result");
  if(value==null)return;
  WorkerTermuxInstall.record(context,value,intent.getStringExtra("worker_sha256"));
 }
}
