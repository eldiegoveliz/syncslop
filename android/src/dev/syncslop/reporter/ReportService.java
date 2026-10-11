package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.os.*;
import android.content.pm.ServiceInfo;
import org.json.*;
import java.util.concurrent.*;

public class ReportService extends Service {
 private ScheduledExecutorService executor;
 private long previousCpu=-1, previousTime=-1;
 static android.content.SharedPreferences prefs(Context c){return c.getSharedPreferences("reporter",MODE_PRIVATE);}
 @Override public void onCreate(){
  super.onCreate();
  NotificationManager manager=(NotificationManager)getSystemService(NOTIFICATION_SERVICE);
  manager.createNotificationChannel(new NotificationChannel("reporting","Resource reporting",NotificationManager.IMPORTANCE_LOW));
  PendingIntent open=PendingIntent.getActivity(this,0,new Intent(this,MainActivity.class),PendingIntent.FLAG_IMMUTABLE);
  Notification notification=new Notification.Builder(this,"reporting").setSmallIcon(android.R.drawable.stat_notify_sync)
   .setContentTitle("Syncslop reporting is on").setContentText("Updates your private dashboard once a minute")
   .setContentIntent(open).setOngoing(true).build();
  if(Build.VERSION.SDK_INT>=34)startForeground(1,notification,ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
  else startForeground(1,notification);
  executor=Executors.newSingleThreadScheduledExecutor();
  executor.scheduleWithFixedDelay(()->sendReport(),0,60,TimeUnit.SECONDS);
 }
 private void sendReport(){
  String command=null;
  try{
   if(!prefs(this).getBoolean("enabled",false))return;
   JSONObject value=sample();
   Net.post(prefs(this).getString("server",""),"/api/report",value,prefs(this).getString("token",null));
   prefs(this).edit().putString("status","Reporting. Last sent "+new java.text.SimpleDateFormat("HH:mm:ss").format(new java.util.Date())).apply();
  }catch(Exception e){prefs(this).edit().putString("status","Waiting to report: "+e.getMessage()).apply();}
  try{
   String management=prefs(this).getString("management_report",null);
   if(management!=null&&System.currentTimeMillis()-prefs(this).getLong("management_at",0)<180000){
    JSONObject result=Net.post(prefs(this).getString("server",""),"/api/management/report",new JSONObject(management),prefs(this).getString("token",null));
    if(!result.isNull("command"))command=result.getJSONObject("command").toString();
   }
  }catch(Exception e){prefs(this).edit().putString("termux_status","Management waiting: "+e.getMessage()).apply();}
  if(prefs(this).getBoolean("termux",false))try{TermuxAccess.collect(this,command);}
  catch(Exception e){prefs(this).edit().putString("termux_status",e.getMessage()).apply();}
  Updater.check(this,false);
 }
 private JSONObject sample() throws Exception {
  ActivityManager.MemoryInfo memory=new ActivityManager.MemoryInfo();
  ((ActivityManager)getSystemService(ACTIVITY_SERVICE)).getMemoryInfo(memory);
  StatFs disk=new StatFs(getFilesDir().getAbsolutePath());
  JSONObject resources=new JSONObject();
  resources.put("cpu_percent",JSONObject.NULL); resources.put("logical_cpus",Runtime.getRuntime().availableProcessors());
  resources.put("memory_total_bytes",memory.totalMem);resources.put("memory_used_bytes",Math.max(0,memory.totalMem-memory.availMem));
  resources.put("swap_used_bytes",JSONObject.NULL);resources.put("disk_total_bytes",disk.getTotalBytes());resources.put("disk_free_bytes",disk.getAvailableBytes());
  Intent battery=registerReceiver(null,new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
  resources.put("battery_percent",battery==null||battery.getIntExtra(BatteryManager.EXTRA_SCALE,0)<=0?JSONObject.NULL:
    Math.max(0,Math.min(100,100.0*battery.getIntExtra(BatteryManager.EXTRA_LEVEL,0)/battery.getIntExtra(BatteryManager.EXTRA_SCALE,100))));
  long cpu=android.os.Process.getElapsedCpuTime(),now=SystemClock.elapsedRealtime();
  JSONObject process=new JSONObject();process.put("pid",android.os.Process.myPid());process.put("name","Syncslop Reporter");process.put("role","reporter");
  process.put("cpu_percent_one_core",previousCpu<0?JSONObject.NULL:100.0*Math.max(0,cpu-previousCpu)/Math.max(1,now-previousTime));
  // /proc/self/statm reports resident pages. Keep the app-only scope explicit.
  Object rss=JSONObject.NULL;
  try{String[] fields=new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("/proc/self/statm"))).trim().split("\\s+");rss=Long.parseLong(fields[1])*android.system.Os.sysconf(android.system.OsConstants._SC_PAGESIZE);}catch(Exception ignored){}
  process.put("rss_bytes",rss);process.put("sampled_at",System.currentTimeMillis()/1000);previousCpu=cpu;previousTime=now;
  JSONArray processes=new JSONArray();processes.put(process);
  JSONArray unavailable=new JSONArray();unavailable.put("system CPU");unavailable.put("swap usage");
  String scope="app-only";
  String termux=prefs(this).getString("termux_report",null);
  if(termux!=null&&System.currentTimeMillis()-prefs(this).getLong("termux_at",0)<180000){
   JSONArray rows=new JSONObject(termux).getJSONArray("processes");
   for(int i=0;i<rows.length()&&processes.length()<32;i++)if(rows.getJSONObject(i).getInt("pid")!=android.os.Process.myPid())processes.put(rows.getJSONObject(i));
   scope="app-and-termux";
  }else unavailable.put("Termux processes");
  JSONObject report=new JSONObject();report.put("version",1);report.put("platform","android");report.put("sampled_at",System.currentTimeMillis()/1000);
  report.put("scope",scope);report.put("resources",resources);report.put("processes",processes);report.put("unavailable",unavailable);
  android.content.pm.PackageInfo info=getPackageManager().getPackageInfo(getPackageName(),0);
  JSONObject client=new JSONObject();client.put("app_version_code",Updater.version(info));client.put("app_version_name",info.versionName);
  client.put("auto_updates",prefs(this).getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls());
  client.put("termux_status",shortStatus(prefs(this).getString("termux_status","Termux access not enabled")));
  client.put("update_status",shortStatus(prefs(this).getString("update_status","Automatic updates are off")));
  client.put("peer_status",shortStatus(prefs(this).getString("peer_status","Standalone sync is not installed")));
  report.put("client",client);return report;
 }
 private String shortStatus(String value){if(value==null||value.isEmpty())return "No status available";return value.substring(0,Math.min(240,value.length()));}
 @Override public int onStartCommand(Intent i,int flags,int id){return START_STICKY;}
 @Override public IBinder onBind(Intent i){return null;}
 @Override public void onDestroy(){if(executor!=null)executor.shutdownNow();super.onDestroy();}
}
