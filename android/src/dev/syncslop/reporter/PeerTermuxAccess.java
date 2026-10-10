package dev.syncslop.reporter;
import android.app.PendingIntent;
import android.content.*;
import android.content.pm.PackageManager;
import org.json.JSONObject;
import java.io.*;
import java.util.Base64;

/** Only fixed, typed peer operations cross the Termux boundary. */
final class PeerTermuxAccess {
 static final String PROGRAM = "import base64,importlib.util,json,os,sys,tempfile\nfrom pathlib import Path\npayload=json.load(sys.stdin)\ntry:\n source=base64.b64decode(payload['installer'],validate=True)\n home=Path.home()\n cache=home/'.cache';cache.mkdir(exist_ok=True,mode=0o700)\n with tempfile.TemporaryDirectory(prefix='syncslop-apk-',dir=cache) as temporary:\n  work=Path(temporary);module_path=work/'peer_installer.py';module_path.write_bytes(source)\n  spec=importlib.util.spec_from_file_location('syncslop_apk_installer',module_path)\n  module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)\n  request=payload['request']\n  if request.get('action')=='bootstrap':\n   selected=Path(request.get('data_root') or home/'Syncslop-peer')\n   if not selected.is_absolute():raise ValueError('Folder must be absolute')\n   request['data_root']=str(selected.resolve(strict=False))\n  arguments={'trusted_public_key':payload['public_key']}\n  if 'bundle' in payload:\n   bundle=work/'peer.zip';bundle.write_bytes(base64.b64decode(payload['bundle'],validate=True))\n   metadata=work/'peer.json';metadata.write_text(json.dumps(payload['metadata']))\n   arguments.update(bundle_path=bundle,metadata_path=metadata)\n  result=module.android_action(request,**arguments)\n  print(json.dumps({'peer_result':result,'action':request['action']}))\nexcept Exception as error:\n message=str(error);reason='setup'\n if 'populated' in message:reason='empty_folder'\n elif 'writable' in message or isinstance(error,PermissionError):reason='storage_permission'\n elif 'signature' in message or 'trust' in message:reason='signed_release'\n elif 'channel' in message or 'HTTPS' in message:reason='update_channel'\n print(json.dumps({'peer_error':type(error).__name__,'peer_reason':reason}))\n";
 private static byte[] asset(Context context,String name) throws Exception {
  try(InputStream input=context.getAssets().open(name);ByteArrayOutputStream output=new ByteArrayOutputStream()){
   byte[] b=new byte[4096];int n;while((n=input.read(b))!=-1){output.write(b,0,n);if(output.size()>512*1024)throw new IOException("Peer asset too large");}
   return output.toByteArray();
  }
 }
 static boolean supported(String version) {
  java.util.regex.Matcher m=java.util.regex.Pattern.compile("^(\\d+)\\.(\\d+)").matcher(version==null?"":version);
  return m.find()&&(Integer.parseInt(m.group(1))>0||Integer.parseInt(m.group(2))>=109);
 }
 static final String PREPARE = "if [ ! -x /data/data/com.termux/files/usr/bin/python ] || [ ! -x /data/data/com.termux/files/usr/bin/openssl ]; then exec /data/data/com.termux/files/usr/bin/pkg install -y python openssl; fi";
 static synchronized void send(Context context,String action) throws Exception {
  if(!action.matches("prepare|bootstrap|start|stop|status|open|check_update|update|rollback|prerequisites"))throw new IOException("Unsupported peer action");
  if(context.checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)throw new IOException("Enable Termux access first");
  if(!supported(context.getPackageManager().getPackageInfo("com.termux",0).versionName))throw new IOException("Install Termux 0.109 or newer");
  SharedPreferences prefs=ReportService.prefs(context);
  if(System.currentTimeMillis()<prefs.getLong("peer_running_until",0))return;
  JSONObject request=new JSONObject();request.put("action",action);
  String metadata=prefs.getString("peer_metadata_url","").trim(),data=prefs.getString("peer_data_root","").trim();
  if(!metadata.isEmpty()&&(action.equals("bootstrap")||action.equals("check_update")||action.equals("update")))request.put("metadata_url",metadata);
  if(action.equals("bootstrap")&&!data.isEmpty())request.put("data_root",data);
  JSONObject payload=new JSONObject();payload.put("request",request);
  Intent command=new Intent("com.termux.RUN_COMMAND");command.setClassName("com.termux","com.termux.app.RunCommandService");
  if(action.equals("prepare")){
   command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/sh");
   command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-c",PREPARE});
  }else if(action.equals("prerequisites")){
   command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/pkg");
   command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"install","-y","python","openssl"});
  }else{
   payload.put("installer",Base64.getEncoder().encodeToString(asset(context,"peer_installer.py")));
   payload.put("public_key",new JSONObject(new String(asset(context,"peer_release_key.json"),"UTF-8")));
   if(action.equals("bootstrap")){
    payload.put("bundle",Base64.getEncoder().encodeToString(asset(context,"peer_bundle.zip")));
    payload.put("metadata",new JSONObject(new String(asset(context,"peer_bundle.json"),"UTF-8")));
   }
   String stdin=payload.toString();if(stdin.getBytes("UTF-8").length>700*1024)throw new IOException("Peer package exceeds Android IPC limit");
   command.putExtra("com.termux.RUN_COMMAND_PATH","/data/data/com.termux/files/usr/bin/python");
   command.putExtra("com.termux.RUN_COMMAND_ARGUMENTS",new String[]{"-B","-c",PROGRAM});
   command.putExtra("com.termux.RUN_COMMAND_STDIN",stdin);
  }
  Intent resultIntent=new Intent(context,PeerTermuxResult.class);resultIntent.putExtra("peer_action",action);
  PendingIntent result=PendingIntent.getBroadcast(context,73+java.util.Arrays.asList("prepare","bootstrap","start","stop","status","open","check_update","update","rollback","prerequisites").indexOf(action),resultIntent,PendingIntent.FLAG_UPDATE_CURRENT|PendingIntent.FLAG_MUTABLE);
  command.putExtra("com.termux.RUN_COMMAND_BACKGROUND",true);
  command.putExtra("com.termux.RUN_COMMAND_PENDING_INTENT",result);
  prefs.edit().putLong("peer_running_until",System.currentTimeMillis()+120000).putString("peer_status",action.equals("prepare")?"Preparing standalone sync…":"Sync "+action+" requested").apply();
  try{context.startService(command);}catch(Exception error){prefs.edit().putLong("peer_running_until",0).apply();throw error;}
 }
}
