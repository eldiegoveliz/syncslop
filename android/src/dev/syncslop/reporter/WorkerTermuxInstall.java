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
 *
 * Once installed, the same program checks the worker: when the app opens, after
 * a reboot and every 15 minutes while the app monitors sync. A stopped worker is
 * started again unless it was paused. A keeper command then stays with it, because
 * Android may end everything Termux started once Termux has no command running.
 */
final class WorkerTermuxInstall {
 static final String PERMISSION="com.termux.permission.RUN_COMMAND";
 static final long RUN_WINDOW=4*60*1000L, RETRY_BUSY=2*60*1000L, RETRY_FAILED=10*60*1000L, RETRY_DIED=60*1000L, RETRY_ABSENT=24*60*60*1000L,
  CHECK_EVERY=15*60*1000L, CHECK_ON_OPEN=60*1000L;
 static final String PROGRAM="import base64,hashlib,json,socket,sys,time\nfrom pathlib import Path\n"+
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
  "  wanted=payload.get('start') is True\n"+
  "  if not result.get('running') and (wanted or result['result']=='current' and result.get('desired')):\n"+
  "   import fcntl\n"+
  "   with open(manager.root/'manager.lock','a+') as lock:\n"+
  "    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"+
  "    except BlockingIOError:result['result']='busy'\n"+
  "    else:\n"+
  "     # A supervisor that is already starting the worker must not get a rival.\n"+
  "     supervised=False\n"+
  "     with open(manager.root/'supervisor.lock','a+') as guard:\n"+
  "      try:fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"+
  "      except BlockingIOError:supervised=True\n"+
  "     limit=time.monotonic()+(30 if supervised else 0)\n"+
  "     while not manager.probe()['running'] and time.monotonic()<limit:time.sleep(.5)\n"+
  "     if not manager.probe()['running']:\n"+
  "      if wanted and (supervised or manager.running()):\n"+
  "       try:manager.stop()\n"+
  "       except Exception:\n"+
  "        manager.state['desired']=True;manager.save()\n"+
  "        raise\n"+
  "       with open(manager.root/'supervisor.lock','a+') as guard:fcntl.flock(guard,fcntl.LOCK_EX)\n"+
  "      if not supervised or wanted:manager.start()\n"+
  "     result['running']=manager.probe()['running'];result['desired']=bool(manager.state.get('desired'))\n"+
  "  bundle=Path(manager.state['bundle'])\n"+
  "  result['conflict_copy']='\"conflict_copy\": True' in (bundle/'device_agent.py').read_text()\n"+
  " print(json.dumps({'worker_install':result}))\n"+
  "except Exception as error:fail(stage,error)\n";

 /**
  * Runs for as long as the worker should. It waits while another supervisor has the worker and
  * takes over when that one ends. The manager lock keeps it out of updates and pauses.
  */
 static final String KEEPER="import fcntl,json,subprocess,sys,time\nfrom pathlib import Path\n"+
  "home=Path.home();root=home/'.local/state/syncslop-manager'\n"+
  "def taken():\n"+
  " with open(root/'supervisor.lock','a+') as lock:\n"+
  "  try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"+
  "  except BlockingIOError:return True\n"+
  " return False\n"+
  "def keep():\n"+
  " while True:\n"+
  "  with open(root/'supervisor.lock','a+') as lock:fcntl.flock(lock,fcntl.LOCK_EX)\n"+
  "  with open(root/'manager.lock','a+') as operation:\n"+
  "   fcntl.flock(operation,fcntl.LOCK_EX)\n"+
  "   state=json.loads((root/'local.json').read_bytes())\n"+
  "   if not state.get('desired'):return\n"+
  "   if taken():continue\n"+
  "   child=subprocess.Popen([sys.executable,str(Path(state['bundle'])/'device_manager.py'),'--device','phone','--server',sys.argv[1],'--state-home',str(home),'--supervise'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)\n"+
  "   limit=time.monotonic()+30\n"+
  "   while child.poll() is None and not taken() and time.monotonic()<limit:time.sleep(.2)\n"+
  "  child.wait();time.sleep(5)\n"+
  "try:\n"+
  " with open(root/'app-keeper.lock','a+') as single:\n"+
  "  fcntl.flock(single,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"+
  "  keep()\n"+
  "except (OSError,ValueError,KeyError):pass\n";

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

 private static boolean healthy(SharedPreferences prefs) {
  String state=prefs.getString("worker_install_state","");
  return state.equals("installed")||state.equals("current");
 }

 /** The app came to the front: look again unless the worker was checked in the last minute. */
 static boolean opened(Context context) {
  SharedPreferences prefs=ReportService.prefs(context);
  long since=System.currentTimeMillis()-prefs.getLong("worker_install_at",0);
  if(healthy(prefs)&&(since>=CHECK_ON_OPEN||since<0))prefs.edit().remove("worker_check_at").apply();
  return maybe(context,false);
 }

 /** After a reboot nothing from before is running, so earlier waits no longer apply. */
 static void rebooted(Context context) {
  ReportService.prefs(context).edit().remove("worker_check_at").remove("worker_install_running_until").apply();
 }

 /** The person asked for a running worker, so this also ends a pause or replaces a stuck worker. */
 static boolean start(Context context) {
  return maybe(context,true,true);
 }

 /** Installs a bundle that has not been settled yet, or checks a settled worker when that is due. Forced runs do not wait. */
 static boolean maybe(Context context,boolean force) {
  return maybe(context,force,false);
 }

 private static synchronized boolean maybe(Context context,boolean force,boolean start) {
  SharedPreferences prefs=ReportService.prefs(context);
  if(!connected(prefs))return false;
  long now=System.currentTimeMillis();
  if(now<prefs.getLong("worker_install_running_until",0))return false;
  String sha;
  try{sha=bundled(context).getString("sha256");}catch(Exception error){return false;}
  boolean settled=sha.equals(prefs.getString("worker_install_done",""));
  if(!force&&now<prefs.getLong(settled?"worker_check_at":"worker_install_next_at",0))return false;
  String blocked=blocker(context);
  if(!blocked.isEmpty()){
   // Repeated background checks must not redraw the screen for the same answer.
   if(!force&&blocked.equals(prefs.getString("worker_install_state","")))return false;
   prefs.edit().putString("worker_install_state",blocked).putString("worker_install_reason","")
     .putLong("worker_install_at",now).apply();
   return false;
  }
  try{
   // A routine check of a healthy worker changes nothing on screen.
   send(context,prefs,sha,start,start?"starting":settled&&healthy(prefs)?prefs.getString("worker_install_state",""):"running");
   return true;
  }catch(Exception error){
   prefs.edit().putLong("worker_install_running_until",0).putString("worker_install_state","failed")
     .putString("worker_install_reason",settled?"check":"launch").putLong("worker_install_at",now)
     .putLong("worker_install_next_at",now+RETRY_FAILED).putLong("worker_check_at",now+RETRY_FAILED).apply();
   return false;
  }
 }

 private static void send(Context context,SharedPreferences prefs,String sha,boolean start,String state) throws Exception {
  JSONObject payload=new JSONObject()
    .put("manager",Base64.getEncoder().encodeToString(PeerTermuxAccess.asset(context,"device_manager.py")))
    .put("public_key",new JSONObject(new String(PeerTermuxAccess.asset(context,"release_key.json"),StandardCharsets.UTF_8)))
    .put("metadata",new JSONObject(new String(PeerTermuxAccess.asset(context,"worker_agent.json"),StandardCharsets.UTF_8)))
    .put("bundle",Base64.getEncoder().encodeToString(PeerTermuxAccess.asset(context,"worker_agent.zip")))
    .put("server",Net.server(prefs.getString("server",""))).put("start",start);
  byte[] body=payload.toString().getBytes(StandardCharsets.UTF_8);
  String secret=UUID.randomUUID().toString();
  byte[] token=secret.getBytes(StandardCharsets.US_ASCII);
  String digest=Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(body));
  Intent resultIntent=new Intent(context,WorkerInstallResult.class).putExtra("worker_sha256",sha);
  PendingIntent result=PendingIntent.getBroadcast(context,61,resultIntent,PendingIntent.FLAG_UPDATE_CURRENT|PendingIntent.FLAG_MUTABLE);
  Intent command=python(PROGRAM);
  command.putExtra("com.termux.RUN_COMMAND_PENDING_INTENT",result);
  ServerSocket listener=new ServerSocket(0,4,InetAddress.getByName("127.0.0.1"));
  try{
   command.putExtra("com.termux.RUN_COMMAND_STDIN",new JSONObject().put("transfer",new JSONObject()
     .put("port",listener.getLocalPort()).put("token",secret).put("size",body.length).put("sha256",digest)).toString());
   prefs.edit().putLong("worker_install_running_until",System.currentTimeMillis()+RUN_WINDOW)
     .putString("worker_install_state",state).commit();
   TermuxAccess.start(context,command);
   serve(listener,token,body);
  }catch(Exception error){
   try{listener.close();}catch(IOException ignored){}
   throw error;
  }
 }

 private static Intent python(String... program) {
  String[] arguments=new String[program.length+2];
  arguments[0]="-B";arguments[1]="-c";System.arraycopy(program,0,arguments,2,program.length);
  Intent command=new Intent("com.termux.RUN_COMMAND");command.setClassName("com.termux","com.termux.app.RunCommandService");
  command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/python");
  command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",arguments);
  command.putExtra("com.termux.RUN_COMMAND_BACKGROUND",true);
  return command;
 }

 /** Termux stays alive while this command runs. A second one leaves at once. */
 private static void keep(Context context,SharedPreferences prefs) {
  try{TermuxAccess.start(context,python(KEEPER,Net.server(prefs.getString("server",""))));}
  catch(Exception ignored){} // The next check sends it again.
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
  boolean settled=sha!=null&&sha.equals(prefs.getString("worker_install_done","")),hold=false;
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
      else if(desired&&!running)reason=settled?"stopped":"start";
      else{
       state=outcome;next=0;edit.putString("worker_install_done",sha==null?"":sha);hold=running;
       if(outcome.equals("installed"))edit.putInt("worker_install_previous",result.optInt("previous_version",0));
      }
     }else if(outcome.equals("busy")){
      // A routine check that found Termux busy says nothing about a healthy worker.
      state=settled&&healthy(prefs)?prefs.getString("worker_install_state",""):"busy";next=now+RETRY_BUSY;
     }
     else if(outcome.equals("absent")){state="absent";next=now+RETRY_ABSENT;}
     else reason="setup";
    }
   }
  }catch(Exception error){reason="report";}
  // A killed installer may have stopped the worker; the manager restarts it on the next run,
  // so the next launch should not wait long.
  if(reason.equals("check")||reason.equals("exit")||reason.equals("command")||reason.equals("report"))next=now+RETRY_DIED;
  // Nothing was being installed, so do not speak of an update.
  if(settled&&reason.equals("start"))reason="stopped";
  else if(settled&&reason.matches("command|exit|report|transfer|setup"))reason="check";
  edit.putString("worker_install_state",state).putLong("worker_install_next_at",next)
    .putLong("worker_check_at",next==0?now+CHECK_EVERY:next);
  if(!reason.isEmpty())edit.putString("worker_install_reason",reason);
  edit.apply();
  if(hold)keep(context,prefs);
 }
}
