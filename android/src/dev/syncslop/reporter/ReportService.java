package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.net.*;
import android.os.*;
import android.content.pm.ServiceInfo;
import org.json.*;
import java.util.concurrent.*;

public class ReportService extends Service {
 private ScheduledExecutorService executor,syncExecutor;
 private static final SyncStatus.Feed syncFeed=new SyncStatus.Feed();
 private final Handler syncHandler=new Handler(Looper.getMainLooper());
 private volatile boolean stopping;
 private String notificationKey;
 private final Runnable refreshNotification=new Runnable(){public void run(){
  if(stopping)return;
  showSyncNotification();
  syncHandler.postDelayed(this,5000);
 }};
 static SyncStatus currentSyncStatus(Context context){
  SharedPreferences settings=prefs(context);
  String token=settings.getString("token",null);
  if(token==null||token.isEmpty())return SyncStatus.local("unknown","Connect to see sync status","Connect existing dashboard reporting to see sync progress. Standalone sync uses its local page.");
  if(!settings.getBoolean("enabled",false))return SyncStatus.paused();
  return syncFeed.current(settings.getString("server",""),token,System.currentTimeMillis(),SystemClock.elapsedRealtime());
 }
 /** When the last check finished, on the elapsed clock; 0 before the first one. */
 static long lastAttempt(){return syncFeed.attemptedAt();}
 private Notification syncNotification(SyncStatus status,Context text){
  PendingIntent open=PendingIntent.getActivity(this,0,new Intent(this,MainActivity.class),PendingIntent.FLAG_IMMUTABLE);
  PendingIntent sendClipboard=PendingIntent.getActivity(this,2,new Intent(this,ClipboardSendActivity.class),PendingIntent.FLAG_IMMUTABLE);
  return new Notification.Builder(this,"reporting").setSmallIcon(android.R.drawable.stat_notify_sync)
   .setContentTitle(title(status,text)).setContentText(detail(status,text))
   .setStyle(new Notification.BigTextStyle().bigText(detail(status,text)))
   .setOnlyAlertOnce(true).setShowWhen(false).setVisibility(Notification.VISIBILITY_PRIVATE)
   .setProgress(0,0,"syncing".equals(status.state))
   .setContentIntent(open).addAction(new Notification.Action.Builder(android.R.drawable.ic_menu_send,text.getString(R.string.send_clipboard),sendClipboard).build()).setOngoing(true).build();
 }
 private ServerReach reach(SyncStatus status,Context text){
  switch(status.problem){
   case UNREACHABLE:case REFUSED:case UNEXPECTED:return ServerReach.explain(text,status.problem,prefs(this).getString("server",""),status.link);
   default:return null;
  }
 }
 private String title(SyncStatus status,Context text){ServerReach reach=reach(status,text);return reach==null?status.notificationTitle(text):reach.title;}
 private String detail(SyncStatus status,Context text){ServerReach reach=reach(status,text);return reach==null?status.notificationText(text):reach.detail;}
 private void showSyncNotification(){
  SyncStatus status=currentSyncStatus(this);
  Context text=AppLanguage.localized(this);
  String key=text.getString(R.string.send_clipboard)+"\n"+status.state+"\n"+title(status,text)+"\n"+detail(status,text);
  if(key.equals(notificationKey))return;
  try{((NotificationManager)getSystemService(NOTIFICATION_SERVICE)).notify(1,syncNotification(status,text));notificationKey=key;}
  catch(SecurityException ignored){} // Notification permission can be revoked while running.
 }
 private void pollSyncStatus(){
  if(stopping)return;
  SharedPreferences settings=prefs(this);
  if(!settings.getBoolean("enabled",false))return;
  String server=settings.getString("server",""),token=settings.getString("token",null);
  if(token==null||token.isEmpty())return;
  SyncStatus status=SyncStatus.fetch(server,token);
  status.link=ServerReach.link(this);
  synchronized(syncFeed){if(!stopping)syncFeed.accept(server,token,status,SystemClock.elapsedRealtime());}
  syncHandler.post(()->{if(!stopping)showSyncNotification();});
 }
 private ServerReach.Link lastLink;
 private Network lastNetwork;
 private ScheduledFuture<?> networkCheck;
 /** Check soon after this app's network or VPN changes, so a restored connection shows without a tap. */
 private final ConnectivityManager.NetworkCallback networkChanges=new ConnectivityManager.NetworkCallback(){
  @Override public void onCapabilitiesChanged(Network network,NetworkCapabilities capabilities){
   connectionChanged(network,capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN)?ServerReach.Link.VPN:ServerReach.Link.DIRECT);
  }
  @Override public void onLost(Network network){connectionChanged(null,ServerReach.Link.OFFLINE);}
 };
 synchronized void connectionChanged(Network network,ServerReach.Link link){
  if(stopping||link==lastLink&&java.util.Objects.equals(network,lastNetwork))return;
  lastLink=link;lastNetwork=network;
  if(networkCheck!=null)networkCheck.cancel(false);
  // A VPN can need a few seconds after Android reports it, so one failed check is repeated once.
  try{networkCheck=syncExecutor.schedule(()->{
   pollSyncStatus();
   if(!stopping&&currentSyncStatus(this).problem==ServerReach.Problem.UNREACHABLE)syncExecutor.schedule(this::pollSyncStatus,5,TimeUnit.SECONDS);
  },1,TimeUnit.SECONDS);}catch(RejectedExecutionException ignored){} // Stopping.
 }
 private ScheduledFuture<?> clipboardTask;
 private long previousCpu=-1, previousTime=-1;
 static android.content.SharedPreferences prefs(Context c){return c.getSharedPreferences("reporter",MODE_PRIVATE);}
 @Override public void onCreate(){
  super.onCreate();
  NotificationManager manager=(NotificationManager)getSystemService(NOTIFICATION_SERVICE);
  Context text=AppLanguage.localized(this);
  manager.createNotificationChannel(new NotificationChannel("reporting",text.getString(R.string.notification_reporting_channel),NotificationManager.IMPORTANCE_LOW));
  syncFeed.reset();
  Notification notification=syncNotification(currentSyncStatus(this),text);
  if(Build.VERSION.SDK_INT>=34)startForeground(1,notification,ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
  else startForeground(1,notification);
  clipboardTask=ClipboardSync.executor.scheduleWithFixedDelay(()->ClipboardSync.tick(this),0,2,TimeUnit.SECONDS);
  executor=Executors.newSingleThreadScheduledExecutor();
  executor.scheduleWithFixedDelay(()->sendReport(),0,60,TimeUnit.SECONDS);
  // Reporting and Termux/update work must not delay status requests. Avoid catch-up bursts.
  syncExecutor=Executors.newSingleThreadScheduledExecutor();
  syncExecutor.scheduleWithFixedDelay(this::pollSyncStatus,0,30,TimeUnit.SECONDS);
  syncHandler.post(refreshNotification);
  lastLink=ServerReach.link(this);
  try{
   ConnectivityManager network=(ConnectivityManager)getSystemService(CONNECTIVITY_SERVICE);
   lastNetwork=network.getActiveNetwork();
   network.registerDefaultNetworkCallback(networkChanges);watchingNetwork=true;
  }
  catch(RuntimeException ignored){} // The 30-second check still runs.
 }
 private boolean watchingNetwork;
 private void sendReport(){
  SharedPreferences settings=prefs(this);
  if(!settings.getBoolean("enabled",false))return;
  // Needs no diagnostic sharing: this only keeps the phone's own worker running.
  try{WorkerTermuxInstall.maybe(this,false);}catch(RuntimeException ignored){}
  Updater.check(this,false);
  if(!DiagnosticConsent.allowed(settings))return;
  String server=settings.getString("server",""),token=settings.getString("token","");
  String command=null;
  try{
   if(!prefs(this).getBoolean("enabled",false))return;
   JSONObject value=sample();
   if(!server.equals(settings.getString("diagnostic_server",null)))return;
   Net.post(server,"/api/report",value,token);
   prefs(this).edit().putString("status","Reporting. Last sent "+new java.text.SimpleDateFormat("HH:mm:ss").format(new java.util.Date())).apply();
  }catch(Exception e){prefs(this).edit().putString("status","Waiting to report: "+e.getMessage()).apply();}
  try{
   String management=prefs(this).getString("management_report",null);
   if(server.equals(settings.getString("diagnostic_server",null))&&management!=null&&System.currentTimeMillis()-prefs(this).getLong("management_at",0)<180000){
    JSONObject result=Net.post(server,"/api/management/report",new JSONObject(management),token);
    if(!result.isNull("command"))command=result.getJSONObject("command").toString();
   }
  }catch(Exception e){prefs(this).edit().putString("termux_status","Management waiting: "+e.getMessage()).apply();}
  if(prefs(this).getBoolean("termux",false))try{TermuxAccess.collect(this,command);}
  catch(Exception e){prefs(this).edit().putString("termux_status",e.getMessage()).apply();}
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
  client.put("auto_updates",Updater.allowed(this,false)&&getPackageManager().canRequestPackageInstalls());
  client.put("termux_status",shortStatus(prefs(this).getString("termux_status","Termux access not enabled")));
  client.put("update_status",shortStatus(prefs(this).getString("update_status","Automatic updates are off")));
  client.put("peer_status",shortStatus(prefs(this).getString("peer_status","Standalone sync is not installed")));
  report.put("client",client);return report;
 }
 private String shortStatus(String value){if(value==null||value.isEmpty())return "No status available";return value.substring(0,Math.min(240,value.length()));}
 private final java.util.concurrent.atomic.AtomicBoolean refreshQueued=new java.util.concurrent.atomic.AtomicBoolean();
 @Override public int onStartCommand(Intent i,int flags,int id){
  if(i!=null&&"dev.syncslop.reporter.REFRESH_STATUS".equals(i.getAction())&&!stopping&&refreshQueued.compareAndSet(false,true)){
   syncExecutor.execute(()->{try{pollSyncStatus();}finally{refreshQueued.set(false);}});
  }
  return START_STICKY;
 }
 @Override public IBinder onBind(Intent i){return null;}
 @Override public void onDestroy(){
  synchronized(syncFeed){stopping=true;syncFeed.reset();}
  if(watchingNetwork)try{((ConnectivityManager)getSystemService(CONNECTIVITY_SERVICE)).unregisterNetworkCallback(networkChanges);}catch(RuntimeException ignored){}
  syncHandler.removeCallbacksAndMessages(null);
  if(syncExecutor!=null)syncExecutor.shutdownNow();
  if(clipboardTask!=null)clipboardTask.cancel(false);
  if(executor!=null)executor.shutdownNow();
  stopForeground(STOP_FOREGROUND_REMOVE);
  super.onDestroy();
 }
}
