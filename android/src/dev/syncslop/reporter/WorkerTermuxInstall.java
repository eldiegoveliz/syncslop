package dev.syncslop.reporter;
import android.app.PendingIntent;
import android.content.*;
import android.content.pm.PackageManager;
import android.os.Bundle;
import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

/**
 * Installs the signed private-server worker that ships inside the APK.
 *
 * It runs after an app update or on the next launch, through the Termux
 * permission the phone already granted. It needs no server, dashboard or
 * diagnostic sharing: the manager verifies the signed bundle against the key
 * the APK pins, keeps config, pairing, folders and the paused state, never
 * downgrades, and restores the previous worker when the new one does not start.
 */
final class WorkerTermuxInstall {
 static final String PERMISSION="com.termux.permission.RUN_COMMAND";
 static final long RUN_WINDOW=4*60*1000L, RETRY_BUSY=2*60*1000L, RETRY_FAILED=10*60*1000L, RETRY_DIED=60*1000L, RETRY_ABSENT=24*60*60*1000L;
 static final String PROGRAM="import base64,hashlib,json,socket,sys\nfrom pathlib import Path\n"+
  "def fail(stage,error):\n"+
  " kind=type(error).__name__\n"+
  " if kind not in ('SyntaxError','ImportError','ModuleNotFoundError','PermissionError','FileNotFoundError','JSONDecodeError','ValueError','TypeError','KeyError','OSError','TimeoutError','RuntimeError','CalledProcessError','BadZipFile'):kind='Exception'\n"+
  " message=str(error);reason='setup';line=0;trace=error.__traceback__\n"+
  " while trace:\n"+
  "  if trace.tb_frame.f_code.co_filename=='syncslop_manager.py':line=trace.tb_lineno\n"+
  "  trace=trace.tb_next\n"+
  " if 'old worker needs a restart' in message:reason='restart'\n"+
  " elif 'did not start' in message or 'exited before startup' in message:reason='start'\n"+
  " elif 'did not stop' in message:reason='stop'\n"+
  " elif 'Local trash' in message:reason='trash'\n"+
  " elif any(word in message for word in ('signature','signed release','release metadata','sync release','digest','hash','identity','Unexpected')):reason='signed_release'\n"+
  " elif stage=='transfer':reason='transfer'\n"+
  " # Report fixed categories only, never messages, paths or log text.\n"+
  " print(json.dumps({'worker_error':kind,'worker_reason':reason,'worker_stage':stage,'worker_line':max(0,min(100000,line))}))\n"+
  "stage='transfer'\n"+
  "try:\n"+
  " transfer=json.load(sys.stdin)['transfer'];size=transfer['size']\n"+
  " if not 0<size<=2*1024*1024:raise ValueError('Invalid APK payload size')\n"+
  " with socket.create_connection(('127.0.0.1',transfer['port']),timeout=10) as connection:\n"+
  "  connection.sendall(transfer['token'].encode('ascii'))\n"+
  "  with connection.makefile('rb') as stream:body=stream.read(size+1)\n"+
  " if len(body)!=size or hashlib.sha256(body).digest()!=base64.b64decode(transfer['sha256'],validate=True):raise ValueError('Invalid APK payload')\n"+
  " payload=json.loads(body)\n"+
  " stage='install'\n"+
  " source=base64.b64decode(payload['manager'],validate=True).decode('utf-8')\n"+
  " m={'__name__':'syncslop_worker_install','SYNCSLOP_RELEASE_KEY':payload['public_key'],'SYNCSLOP_MANAGER_SOURCE':source}\n"+
  " exec(compile(source,'syncslop_manager.py','exec'),m)\n"+
  " result=m['install_local']('phone',payload['server'],payload['metadata'],base64.b64decode(payload['bundle'],validate=True))\n"+
  " if result.get('agent_version'):\n"+
  "  stage='verify'\n"+
  "  manager=m['DeviceManager']('phone',payload['server'])\n"+
  "  if result['result']=='current' and result.get('desired') and not result.get('running'):\n"+
  "   import fcntl\n"+
  "   with open(manager.root/'manager.lock','a+') as lock:\n"+
  "    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"+
  "    except BlockingIOError:result['result']='busy'\n"+
  "    else:manager.start();result['running']=manager.probe()['running']\n"+
  "  bundle=Path(manager.state['bundle'])\n"+
  "  result['conflict_copy']='\"conflict_copy\": True' in (bundle/'device_agent.py').read_text()\n"+
  " print(json.dumps({'worker_install':result}))\n"+
  "except Exception as error:fail(stage,error)\n";

 static JSONObject bundled(Context context) throws Exception {
  return new JSONObject(new String(PeerTermuxAccess.asset(context,"worker_agent.json"),StandardCharsets.UTF_8)).getJSONObject("release");
 }

 static boolean connected(SharedPreferences prefs) {
  return !prefs.getString("token","").isEmpty()&&!prefs.getString("server","").trim().isEmpty();
 }

 /** Fixed reasons the app can act on before Termux runs anything. */
 static String blocker(Context context) {
  try{
   if(!PeerTermuxAccess.supported(context.getPackageManager().getPackageInfo("com.termux",0).versionName))return "termux_old";
  }catch(PackageManager.NameNotFoundException error){return "termux_missing";}
  if(context.checkSelfPermission(PERMISSION)!=PackageManager.PERMISSION_GRANTED)return "permission";
  return "";
 }

 /** Starts an install when this bundle has not been settled yet. Forced runs ignore the retry delay. */
 static synchronized boolean maybe(Context context,boolean force) {
  SharedPreferences prefs=ReportService.prefs(context);
  if(!connected(prefs))return false;
  long now=System.currentTimeMillis();
  if(now<prefs.getLong("worker_install_running_until",0))return false;
  String sha;
  try{sha=bundled(context).getString("sha256");}catch(Exception error){return false;}
  if(!force&&(sha.equals(prefs.getString("worker_install_done","")) || now<prefs.getLong("worker_install_next_at",0)))return false;
  String blocked=blocker(context);
  if(!blocked.isEmpty()){
   prefs.edit().putString("worker_install_state",blocked).putString("worker_install_reason","")
     .putLong("worker_install_at",now).apply();
   return false;
  }
  try{
   send(context,prefs,sha);
   return true;
  }catch(Exception error){
   prefs.edit().putLong("worker_install_running_until",0).putString("worker_install_state","failed")
     .putString("worker_install_reason","launch").putLong("worker_install_at",now)
     .putLong("worker_install_next_at",now+RETRY_FAILED).apply();
   return false;
  }
 }

 private static void send(Context context,SharedPreferences prefs,String sha) throws Exception {
  JSONObject payload=new JSONObject()
    .put("manager",Base64.getEncoder().encodeToString(PeerTermuxAccess.asset(context,"device_manager.py")))
    .put("public_key",new JSONObject(new String(PeerTermuxAccess.asset(context,"release_key.json"),StandardCharsets.UTF_8)))
    .put("metadata",new JSONObject(new String(PeerTermuxAccess.asset(context,"worker_agent.json"),StandardCharsets.UTF_8)))
    .put("bundle",Base64.getEncoder().encodeToString(PeerTermuxAccess.asset(context,"worker_agent.zip")))
    .put("server",Net.server(prefs.getString("server","")));
  byte[] body=payload.toString().getBytes(StandardCharsets.UTF_8);
  String secret=UUID.randomUUID().toString();
  byte[] token=secret.getBytes(StandardCharsets.US_ASCII);
  String digest=Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(body));
  Intent resultIntent=new Intent(context,WorkerInstallResult.class).putExtra("worker_sha256",sha);
  PendingIntent result=PendingIntent.getBroadcast(context,61,resultIntent,PendingIntent.FLAG_UPDATE_CURRENT|PendingIntent.FLAG_MUTABLE);
  Intent command=new Intent("com.termux.RUN_COMMAND");command.setClassName("com.termux","com.termux.app.RunCommandService");
  command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/python");
  command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-B","-c",PROGRAM});
  command.putExtra("com.termux.RUN_COMMAND_BACKGROUND",true);
  command.putExtra("com.termux.RUN_COMMAND_PENDING_INTENT",result);
  ServerSocket listener=new ServerSocket(0,4,InetAddress.getByName("127.0.0.1"));
  try{
   command.putExtra("com.termux.RUN_COMMAND_STDIN",new JSONObject().put("transfer",new JSONObject()
     .put("port",listener.getLocalPort()).put("token",secret).put("size",body.length).put("sha256",digest)).toString());
   prefs.edit().putLong("worker_install_running_until",System.currentTimeMillis()+RUN_WINDOW)
     .putString("worker_install_state","running").commit();
   context.startService(command);
   serve(listener,token,body);
  }catch(Exception error){
   try{listener.close();}catch(IOException ignored){}
   throw error;
  }
 }

 // The bundle travels over loopback, never through Binder, as for the standalone engine.
 private static void serve(ServerSocket listener,byte[] token,byte[] body) {
  Thread transfer=new Thread(()->{
   long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(30);
   try(ServerSocket server=listener){
    long remaining;
    while((remaining=deadline-System.nanoTime())>0){
     server.setSoTimeout(Math.max(1,(int)TimeUnit.NANOSECONDS.toMillis(remaining)));
     try(Socket client=server.accept()){
      client.setSoTimeout(1000);
      byte[] offered=new byte[token.length];
      new DataInputStream(client.getInputStream()).readFully(offered);
      if(MessageDigest.isEqual(token,offered)){client.getOutputStream().write(body);return;}
     }catch(SocketTimeoutException|EOFException ignored){}
    }
   }catch(IOException ignored){}
  },"syncslop-worker-payload");
  transfer.setDaemon(true);
  transfer.start();
 }

 /** Records the outcome. Only fixed fields are kept: no stdout text, paths or messages. */
 static void record(Context context,Bundle value,String sha) {
  SharedPreferences prefs=ReportService.prefs(context);
  long now=System.currentTimeMillis();
  SharedPreferences.Editor edit=prefs.edit().putLong("worker_install_running_until",0).putLong("worker_install_at",now)
    .remove("worker_install_reason");
  int bundledVersion=0;
  try{bundledVersion=bundled(context).getInt("agent_version");}catch(Exception ignored){}
  String state="failed",reason="";long next=now+RETRY_FAILED;
  try{
   if(value.getInt("exitCode",-1)!=0||value.getInt("err",-1)!=-1){
    reason=value.getInt("err",-1)!=-1?"command":"exit";
   }else{
    String stdout=value.getString("stdout","");
    if(stdout.length()>16*1024)throw new IOException("Oversized result");
    JSONObject report=new JSONObject(stdout.trim());
    JSONObject result=report.optJSONObject("worker_install");
    if(result==null){
     reason=report.optString("worker_reason","setup");
     if(!reason.matches("restart|start|stop|trash|signed_release|transfer|setup"))reason="setup";
    }else{
     String outcome=result.optString("result");
     int version=result.optInt("agent_version",0);
     boolean running=result.optBoolean("running"),desired=result.optBoolean("desired"),capable=result.optBoolean("conflict_copy");
     edit.putInt("worker_install_version",version).putBoolean("worker_install_running",running)
       .putBoolean("worker_install_desired",desired).putBoolean("worker_install_capable",capable);
     if(outcome.equals("installed")||outcome.equals("current")){
      if(version<bundledVersion||!capable)reason="verify";
      else if(desired&&!running)reason="start";
      else{
       state=outcome;next=0;edit.putString("worker_install_done",sha==null?"":sha);
       if(outcome.equals("installed"))edit.putInt("worker_install_previous",result.optInt("previous_version",0));
      }
     }else if(outcome.equals("busy")){state="busy";next=now+RETRY_BUSY;}
     else if(outcome.equals("absent")){state="absent";next=now+RETRY_ABSENT;}
     else reason="setup";
    }
   }
  }catch(Exception error){reason="report";}
  // A killed installer may have stopped the worker; the manager restarts it on the next run,
  // so the next launch should not wait long.
  if(reason.equals("exit")||reason.equals("command")||reason.equals("report"))next=now+RETRY_DIED;
  edit.putString("worker_install_state",state).putLong("worker_install_next_at",next);
  if(!reason.isEmpty())edit.putString("worker_install_reason",reason);
  edit.apply();
 }
}
