package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.os.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

final class TermuxAccess {
 static void collect(Context context) throws Exception {
  collect(context,null);
 }
 private static String asset(Context context,String name) throws Exception {
  ByteArrayOutputStream output=new ByteArrayOutputStream();
  try(InputStream input=context.getAssets().open(name)){byte[] b=new byte[4096];int n;while((n=input.read(b))!=-1)output.write(b,0,n);}
  return output.toString("UTF-8");
 }
 private static String decoded(String value) {
  // JSON string escapes (notably Android's \/) are not Python string escapes.
  return "base64.b64decode('"+Base64.getEncoder().encodeToString(value.getBytes(StandardCharsets.UTF_8))+"').decode('utf-8')";
 }
 static String program(String manager,String resources,String key,String server,String operation) throws IOException {
  return program(manager,resources,key,server,operation,false);
 }
 static String program(String manager,String resources,String key,String server,String operation,boolean localUpdates) throws IOException {
  String program="import base64,json,time\nfrom pathlib import Path\n"+
   "def diagnostic(stage,error):\n"+
   " kind=type(error).__name__\n"+
   " if kind not in ('SyntaxError','IndentationError','ImportError','ModuleNotFoundError','PermissionError','FileNotFoundError','JSONDecodeError','ValueError','TypeError','KeyError','OSError','TimeoutError','RuntimeError'):kind='Exception'\n"+
   " line=getattr(error,'lineno',0) or 0;trace=error.__traceback__\n"+
   " while trace is not None:\n"+
   "  if not isinstance(error,SyntaxError):line=trace.tb_lineno\n"+
   "  trace=trace.tb_next\n"+
   " return {'stage':stage,'error':kind,'line':max(0,min(100000,int(line)))}\n"+
   "report={};failure=None\n"+
   "try:\n"+
   " source="+decoded(manager)+"\n"+
   " m={'__name__':'syncslop_manager','SYNCSLOP_RELEASE_KEY':json.loads("+decoded(key)+"),'SYNCSLOP_MANAGER_SOURCE':source"+(localUpdates?",'SYNCSLOP_LOCAL_UPDATES':True":"")+"}\n"+
   " exec(compile(source,'syncslop_manager.py','exec'),m)\n"+
   " manager=m['manager_for']('phone',"+decoded(server)+")\n"+
   // The bundled worker install takes the same lock; never run both at once.
   " import fcntl\n"+
   " state=Path.home()/'.local/state/syncslop-manager';state.mkdir(parents=True,exist_ok=True,mode=0o700)\n"+
   " lock=open(state/'manager.lock','a+')\n"+
   " try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);held=True\n"+
   " except BlockingIOError:held=False\n"+
   " if held:manager.ensure_ready()\n"+
   (operation==null?"":" if not held:raise RuntimeError('Another device operation is running')\n manager.execute(json.loads("+decoded(operation)+"))\n")+
   " report['management']=manager.probe()\n"+
   "except Exception as error:\n"+
   " failure=diagnostic('management',error)\n"+
   " report['management']={'version':1,'sampled_at':int(time.time()),'available':False,'running':False,'agent_version':None,'config_sha256':None,'collections':{},'last_result':None,'error':'Termux management failed ('+failure['error']+' at line '+str(failure['line'])+')'}\n"+
   "try:\n"+
   " r={'__name__':'syncslop_resources'}\n"+
   " exec(compile("+decoded(resources)+",'syncslop_resources.py','exec'),r)\n"+
   " collector=r['Collector']();collector.sample(Path.home(),'android');time.sleep(1)\n"+
   " report.update(collector.sample(Path.home(),'android'))\n"+
   "except Exception as error:failure=diagnostic('resources',error)\n"+
   "if failure is not None:report['termux_diagnostic']=failure\n"+
   "print(json.dumps(report))\n";
  // Linux limits each exec argument to 128 KiB on devices with 4 KiB pages.
  if(program.getBytes(StandardCharsets.UTF_8).length>120*1024)throw new IOException("Termux helper command is too large. Update the reporter app.");
  return program;
 }
 // With a signed worker in the APK, the app installs it; the manager skips its own server update.
 private static boolean bundledWorker(Context context) {
  try(InputStream ignored=context.getAssets().open("worker_agent.json")){return true;}catch(IOException error){return false;}
 }
 /**
  * Starts Termux's command service, also while Termux is closed. Android refuses startService for an app
  * in the background, which is where Termux is after a restart. Termux shows its notification at once, as
  * a foreground start requires.
  */
 static void start(Context context,Intent command) throws IOException {
  if(context.startForegroundService(command)==null)throw new IOException("Android did not start Termux");
 }
 static void collect(Context context,String operation) throws Exception {
  if(!DiagnosticConsent.allowed(ReportService.prefs(context)))return;
  if(System.currentTimeMillis()<ReportService.prefs(context).getLong("termux_running_until",0))return;
  if(context.checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)
   throw new IOException("Enable Termux access in the reporter app.");
  String program=program(asset(context,"device_manager.py"),asset(context,"resource_report.py"),asset(context,"release_key.json"),
   Net.server(ReportService.prefs(context).getString("server","")),operation,bundledWorker(context));
  PendingIntent result=PendingIntent.getBroadcast(context,1,new Intent(context,TermuxResult.class),PendingIntent.FLAG_UPDATE_CURRENT|PendingIntent.FLAG_MUTABLE);
  Intent command=new Intent("com.termux.RUN_COMMAND");command.setClassName("com.termux","com.termux.app.RunCommandService");
  command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/python");
  command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-c",program});
  command.putExtra("com.termux.RUN_COMMAND_BACKGROUND",true);command.putExtra("com.termux.RUN_COMMAND_PENDING_INTENT",result);
  ReportService.prefs(context).edit().putLong("termux_running_until",System.currentTimeMillis()+120000).apply();
  try{start(context,command);}catch(Exception e){ReportService.prefs(context).edit().putLong("termux_running_until",0).apply();throw e;}
 }
}
