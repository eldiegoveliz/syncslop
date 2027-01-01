package dev.syncslop.reporter;
import android.app.PendingIntent;
import android.content.*;
import android.content.pm.PackageManager;
import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

/** Only fixed, typed peer operations cross the Termux boundary. */
final class PeerTermuxAccess {
 static final String PROGRAM = "import base64,hashlib,importlib.util,json,os,re,socket,sys,tempfile\nfrom pathlib import Path\ntry:\n payload=json.load(sys.stdin)\n if 'transfer' in payload:\n  transfer=payload['transfer'];size=transfer['size']\n  if not 0<size<=2*1024*1024:raise ValueError('Invalid APK payload size')\n  with socket.create_connection(('127.0.0.1',transfer['port']),timeout=10) as connection:\n   connection.sendall(transfer['token'].encode('ascii'))\n   with connection.makefile('rb') as stream:body=stream.read(size+1)\n  if len(body)!=size or hashlib.sha256(body).digest()!=base64.b64decode(transfer['sha256'],validate=True):raise ValueError('Invalid APK payload')\n  payload=json.loads(body)\n source=base64.b64decode(payload['installer'],validate=True)\n home=Path.home()\n cache=home/'.cache';cache.mkdir(exist_ok=True,mode=0o700)\n with tempfile.TemporaryDirectory(prefix='syncslop-apk-',dir=cache) as temporary:\n  work=Path(temporary);module_path=work/'peer_installer.py';module_path.write_bytes(source)\n  spec=importlib.util.spec_from_file_location('syncslop_apk_installer',module_path)\n  module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)\n  request=payload['request']\n  if request.get('action')=='bootstrap':\n   selected=Path(request.get('data_root') or home/'Syncslop-peer')\n   if not selected.is_absolute():raise ValueError('Folder must be absolute')\n   request['data_root']=str(selected.resolve(strict=False))\n  arguments={'trusted_public_key':payload['public_key']}\n  if 'metadata' in payload:\n   metadata=work/'peer.json';metadata.write_text(json.dumps(payload['metadata']))\n   arguments.update(metadata_path=metadata)\n  if 'bundle' in payload:\n   bundle=work/'peer.zip';bundle.write_bytes(base64.b64decode(payload['bundle'],validate=True))\n   arguments.update(bundle_path=bundle)\n  log=home/'.local/share/syncslop-peer/peer/runtime.log'\n  log_start=log.stat().st_size if log.is_file() else 0\n  result=module.android_action(request,**arguments)\n  if request['action']=='status':result=module.android_overview(result)\n  print(json.dumps({'peer_result':result,'action':request['action']}))\nexcept Exception as error:\n message=str(error);reason='setup'\n if 'populated' in message:reason='empty_folder'\n elif 'writable' in message or isinstance(error,PermissionError):reason='storage_permission'\n elif 'signature' in message or 'trust' in message:reason='signed_release'\n elif 'channel' in message or 'HTTPS' in message:reason='update_channel'\n trace=error.__traceback__;file='';line=0\n while trace:\n  name=Path(trace.tb_frame.f_code.co_filename).name\n  if name in ('peer_installer.py','peer_app.py','peer_platform.py','peer_engine.py','peer_store.py','peer_transport.py','peer_setup.py','peer_tls.py','network_setup.py','peer_network.py','peer_network_admin.py'):file=name;line=trace.tb_lineno\n  trace=trace.tb_next\n diagnostic={'peer_error':type(error).__name__,'peer_reason':reason,'peer_error_file':file,'peer_error_line':line}\n detail=getattr(error,'diagnostic',{})\n if isinstance(detail,dict):\n  diagnostic.update({name:detail[name] for name in ('peer_runtime_error','peer_runtime_file','peer_runtime_line') if name in detail})\n # Read only output produced during this operation. Export approved exception\n # names and source locations, never log text, paths, messages or credentials.\n if type(error).__name__=='InstallError' and message.startswith(('Peer runtime could not ','Installed peer ')) and 'log_start' in locals():\n  try:\n   with log.open('rb') as output:\n    size=os.fstat(output.fileno()).st_size\n    output.seek(max(log_start if log_start<=size else 0,size-32768))\n    rows=output.read(32768).decode('utf-8',errors='replace').splitlines()\n   runtime_file='';runtime_line=0\n   for row in rows:\n    frame=re.match(r'\\s*File [\\\"](?:[^\\\"]*/)?(peer_[a-z_]+\\.py|network_setup\\.py)[\\\"], line ([0-9]{1,6})(?:,|$)',row)\n    if frame:runtime_file=frame[1];runtime_line=min(100000,int(frame[2]))\n    failure=re.match(r'^(SyntaxError|IndentationError|ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError|JSONDecodeError|ValueError|TypeError|KeyError|AttributeError|NotImplementedError|OSError|TimeoutError|RuntimeError|UnsafePath|StaleFile|LockBusy|PeerError|InstallError|Exception):',row)\n    controlled=re.fullmatch(r'Syncslop could not finish: (SyntaxError|IndentationError|ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError|JSONDecodeError|ValueError|TypeError|KeyError|AttributeError|NotImplementedError|OSError|TimeoutError|RuntimeError|UnsafePath|StaleFile|LockBusy|PeerError|InstallError|Exception)(?: at (peer_[a-z_]+\\.py|network_setup\\.py):([0-9]{1,6}))?',row)\n    if controlled:\n     diagnostic.update(peer_runtime_error=controlled[1],peer_runtime_file=controlled[2] or '',peer_runtime_line=min(100000,int(controlled[3] or 0)))\n    elif failure:\n     diagnostic.update(peer_runtime_error=failure[1],peer_runtime_file=runtime_file,peer_runtime_line=runtime_line)\n  except OSError:pass\n print(json.dumps(diagnostic))\n";
 static byte[] asset(Context context,String name) throws Exception {
  try(InputStream input=context.getAssets().open(name);ByteArrayOutputStream output=new ByteArrayOutputStream()){
   byte[] b=new byte[4096];int n;while((n=input.read(b))!=-1){output.write(b,0,n);if(output.size()>512*1024)throw new IOException("Peer asset too large");}
   return output.toByteArray();
  }
 }
 // Service arguments are delivered asynchronously. Keep the signed ZIP out of
 // Binder, whose async buffer is shared with the recipient's other requests.
 private static void servePayload(ServerSocket listener, byte[] token, byte[] body) {
  Thread transfer=new Thread(()->{
   long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(20);
   try(ServerSocket server=listener){
    long remaining;
    while((remaining=deadline-System.nanoTime())>0){
     server.setSoTimeout(Math.max(1,(int)TimeUnit.NANOSECONDS.toMillis(remaining)));
     try(Socket client=server.accept()){
      client.setSoTimeout(1000);
      byte[] offered=new byte[token.length];
      new DataInputStream(client.getInputStream()).readFully(offered);
      if(MessageDigest.isEqual(token,offered)){
       client.getOutputStream().write(body);
       return;
      }
     }catch(SocketTimeoutException|EOFException ignored){}
    }
   }catch(IOException ignored){}
  },"syncslop-apk-payload");
  transfer.setDaemon(true);
  transfer.start();
 }
 static boolean supported(String version) {
  java.util.regex.Matcher m=java.util.regex.Pattern.compile("^(\\d+)\\.(\\d+)").matcher(version==null?"":version);
  return m.find()&&(Integer.parseInt(m.group(1))>0||Integer.parseInt(m.group(2))>=109);
 }
 // Termux puts the OpenSSL executable in openssl-tool; openssl is the library.
 // Scope dpkg policy to this pkg process. Keep locally edited conffiles, including openssl.cnf.
 static final String BIN="/data/data/com.termux/files/usr/bin/";
 static final String PREPARE =
   "export PATH="+BIN+":$PATH; "
   +"exec 9>>\"$HOME/.syncslop-prepare.lock\"; flock -n 9 || exit 75; "
   +"for journal in "+BIN+"../var/lib/dpkg/updates/[0-9]*; do [ ! -f \"$journal\" ] || exit 76; done; "
   +"ready(){ timeout -k 1 10 "+BIN+"python -c 'import ssl,sqlite3,ctypes' && timeout -k 1 10 "+BIN+"openssl version >/dev/null; }; "
   +"ready 2>/dev/null && exit 0; "
   +"cfg=$(mktemp) || exit 1; trap 'rm -f \"$cfg\"' EXIT; "
   +"echo 'Dpkg::Options:: \"--force-confold\";' >\"$cfg\" || exit 1; "
   +"APT_CONFIG=\"$cfg\" DEBIAN_FRONTEND=noninteractive timeout -k 15 600 "+BIN+"pkg install -y python openssl-tool </dev/null || exit $?; ready";

 private static long duration(String action){
  if("prepare".equals(action)||"prerequisites".equals(action))return 660000;
  return "status".equals(action)?30000:120000;
 }
 static synchronized void checkBoot(Context context){
  SharedPreferences prefs=ReportService.prefs(context);
  int boot=android.provider.Settings.Global.getInt(context.getContentResolver(),android.provider.Settings.Global.BOOT_COUNT,-1);
  if(boot<0||boot==prefs.getLong("peer_boot",-1))return;
  SharedPreferences.Editor edit=prefs.edit().putLong("peer_boot",boot);
  // The first observation after an APK upgrade is not proof of a reboot.
  if(prefs.contains("peer_boot"))edit.remove("peer_elapsed_until").remove("peer_native_id")
    .remove("peer_native_op").remove("peer_native_receipt").remove("peer_overview_at").remove("peer_overview");
  edit.apply();
  expire(prefs);
 }
 static boolean busy(SharedPreferences prefs){
  String action=prefs.getString("peer_active_action","");
  long remaining=prefs.getLong("peer_elapsed_until",0)-android.os.SystemClock.elapsedRealtime();
  // Uptime resets on reboot, including when Android suppresses BOOT_COMPLETED.
  return !action.isEmpty()&&remaining>0&&remaining<=duration(action);
 }
 static final String TIMEOUT="Setup timed out. Open Termux, check your internet connection and retry. If needed, use Setup help.";
 static void setupFailure(SharedPreferences prefs,SharedPreferences.Editor edit,String reason){
  edit.putBoolean("peer_install_pending",false).putString("peer_status",reason);
  if(prefs.getBoolean("peer_enabled",false))edit.putBoolean("peer_overview_failed",true)
    .putBoolean("peer_access_recheck",true).putString("peer_start_error",reason);
 }
 static synchronized void expire(SharedPreferences prefs){
  String action=prefs.getString("peer_active_action","");
  if(action.isEmpty()||busy(prefs))return;
  SharedPreferences.Editor edit=prefs.edit().remove("peer_active_action").remove("peer_attempt").remove("peer_elapsed_until");
  if(action.equals("prepare")||action.equals("bootstrap")||action.equals("prerequisites"))
   setupFailure(prefs,edit,TIMEOUT);
  if(action.equals("start")){
   String retry="Open Termux, return to Syncslop, and try again.";
   edit.putString("peer_start_error",retry).putString("peer_status",retry);
  }
  if(action.equals("native"))edit.putString("peer_native_receipt","{}");
  if(action.equals("status")||action.equals("start")||action.equals("native"))edit.putBoolean("peer_overview_failed",true);
  edit.apply();
 }
 static synchronized void cancelStatus(SharedPreferences prefs){
  if("status".equals(prefs.getString("peer_active_action","")))
   prefs.edit().remove("peer_active_action").remove("peer_attempt").remove("peer_elapsed_until").apply();
 }
 /**
  * Runs for as long as the engine does, so Android keeps Termux active without an open terminal. Without it
  * Android may pause or end the engine once the start command finishes. It only looks every 30 seconds and
  * leaves about a minute and a half after sync stops, which covers an engine update.
  */
 static final String KEEPER="import fcntl,json,os,time\nfrom pathlib import Path\n"
  +"state=Path.home()/'.local/share/syncslop-peer'\n"
  +"def running():\n"
  +" try:\n"
  +"  config=json.loads(Path(json.loads((state/'installation.json').read_bytes())['config_file']).read_bytes())\n"
  +"  os.kill(json.loads((Path(config['private_dir'])/'runtime.json').read_bytes())['identity']['pid'],0)\n"
  +"  return True\n"
  +" except (OSError,ValueError,KeyError,TypeError):return False\n"
  +"try:\n"
  +" with open(state/'app-keeper.lock','a+') as single:\n"
  +"  fcntl.flock(single,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
  +"  missing=0\n"
  +"  while missing<3:\n"
  +"   missing=0 if running() else missing+1\n"
  +"   time.sleep(30)\n"
  +"except OSError:pass\n";
 /** A second keeper leaves at once. */
 static void keep(Context context){
  Intent command=new Intent("com.termux.RUN_COMMAND");command.setClassName("com.termux","com.termux.app.RunCommandService");
  command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/python");
  command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-B","-c",KEEPER});
  command.putExtra("com.termux.RUN_COMMAND_BACKGROUND",true);
  try{TermuxAccess.start(context,command);}catch(Exception ignored){} // Sync runs; the next start sends it again.
 }
 static synchronized void send(Context context,String action) throws Exception {
  send(context,action,null,null,null);
 }
 static synchronized void send(Context context,String action,String operation,String requestId,JSONObject args) throws Exception {
  if(!action.matches("prepare|bootstrap|start|stop|status|open|check_update|update|rollback|bundle_status|bundle_update|resume_update|prerequisites|native"))throw new IOException("Unsupported peer action");
  if(context.checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)throw new IOException("Enable Termux access first");
  if(!supported(context.getPackageManager().getPackageInfo("com.termux",0).versionName))throw new IOException("Install Termux 0.109 or newer");
  SharedPreferences prefs=ReportService.prefs(context);
  checkBoot(context);
  expire(prefs);
  if("prepare".equals(action))cancelStatus(prefs);
  if(busy(prefs)){
   if("prepare".equals(action)&&!"prepare".equals(prefs.getString("peer_active_action","")))throw new IOException("Peer busy");
   return;
  }
  JSONObject request=new JSONObject();request.put("action",action);
  if(action.equals("native"))request.put("operation",operation).put("request_id",requestId).put("args",args);
  String metadata=prefs.getString("peer_metadata_url","").trim(),data=prefs.getString("peer_data_root","").trim();
  if(!metadata.isEmpty()&&(action.equals("bootstrap")||action.equals("check_update")||action.equals("update")))request.put("metadata_url",metadata);
  if(action.equals("bootstrap")&&!data.isEmpty())request.put("data_root",data);
  if(action.equals("bundle_update")){
   String id=prefs.getString("peer_update_request","");
   if(id.isEmpty()){id=java.util.UUID.randomUUID().toString().replace("-","");prefs.edit().putString("peer_update_request",id).commit();}
   request.put("request_id",id);
  }
  if(action.equals("resume_update"))request.put("request_id",prefs.getString("peer_update_request",""));
  JSONObject payload=new JSONObject();payload.put("request",request);
  byte[] packageBody=null;
  Intent command=new Intent("com.termux.RUN_COMMAND");command.setClassName("com.termux","com.termux.app.RunCommandService");
  boolean packages=action.equals("prepare")||action.equals("prerequisites");
  if(packages){
   command.putExtra("com.termux.RUN_COMMAND_PATH",BIN+"sh");
   command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-c",PREPARE});
  }else{
   payload.put("installer",Base64.getEncoder().encodeToString(asset(context,"peer_installer.py")));
   payload.put("public_key",new JSONObject(new String(asset(context,"peer_release_key.json"),"UTF-8")));
   boolean transferBundle=action.equals("bootstrap")||action.equals("bundle_update");
   if(transferBundle){
    payload.put("bundle",Base64.getEncoder().encodeToString(asset(context,"peer_bundle.zip")));
    payload.put("metadata",new JSONObject(new String(asset(context,"peer_bundle.json"),"UTF-8")));
   }
   if(action.equals("bundle_status"))payload.put("metadata",new JSONObject(new String(asset(context,"peer_bundle.json"),"UTF-8")));
   String stdin=payload.toString();
   if(transferBundle)packageBody=stdin.getBytes(StandardCharsets.UTF_8);
   else{
    if(stdin.length()>128*1024)throw new IOException("Peer request exceeds Android IPC limit");
    command.putExtra("com.termux.RUN_COMMAND_STDIN",stdin);
   }
   command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/python");
   command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-B","-c",PROGRAM});
  }
  Intent resultIntent=new Intent(context,PeerTermuxResult.class);resultIntent.putExtra("peer_action",action);
  String attempt=UUID.randomUUID().toString();
  resultIntent.putExtra("peer_attempt",attempt);
  PendingIntent result=PendingIntent.getBroadcast(context,attempt.hashCode(),resultIntent,PendingIntent.FLAG_ONE_SHOT|PendingIntent.FLAG_MUTABLE);
  command.putExtra("com.termux.RUN_COMMAND_BACKGROUND",true);
  command.putExtra("com.termux.RUN_COMMAND_PENDING_INTENT",result);
  SharedPreferences.Editor pending=prefs.edit()
      .putLong("peer_elapsed_until",android.os.SystemClock.elapsedRealtime()+duration(action))
      .putString("peer_active_action",action).putString("peer_attempt",attempt);
  if(!action.equals("status")&&!action.equals("native"))pending.putString("peer_status",action.equals("prepare")?"Preparing standalone sync…":"Sync "+action+" requested");
  ServerSocket listener=null;
  try{
   byte[] token=null;
   if(packageBody!=null){
    String secret=UUID.randomUUID().toString();
    token=secret.getBytes(StandardCharsets.US_ASCII);
    String digest=Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(packageBody));
    listener=new ServerSocket(0,4,InetAddress.getByName("127.0.0.1"));
    JSONObject transfer=new JSONObject().put("port",listener.getLocalPort()).put("token",secret)
        .put("size",packageBody.length).put("sha256",digest);
    command.putExtra("com.termux.RUN_COMMAND_STDIN",new JSONObject().put("transfer",transfer).toString());
   }
   pending.apply();
   TermuxAccess.start(context,command);
   if(listener!=null)servePayload(listener,token,packageBody);
  }catch(Exception error){
   if(listener!=null)try{listener.close();}catch(IOException ignored){}
   prefs.edit().putLong("peer_elapsed_until",0).remove("peer_active_action").remove("peer_attempt").apply();
   throw error;
  }
 }
}
