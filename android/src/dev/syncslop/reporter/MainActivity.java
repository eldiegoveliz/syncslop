package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.provider.*;
import android.database.Cursor;
import android.widget.*;
import org.json.*;
import java.io.*;
import java.nio.charset.StandardCharsets;

public class MainActivity extends Activity {
 private EditText server,code,peerMetadata;
 private TextView peerFolder;
 private TextView status;
 private TextView peerSetupStatus, appUpdateStatus;
 private TextView syncTitle,syncDetail,syncFacts;
 private TextView issueDetails;
 private Button issueToggle;
 private boolean showIssues;
 private android.graphics.drawable.GradientDrawable syncCardBackground;
 private Switch automaticUpdates;
 private boolean refreshingUpdates;
 private String installedVersion="unknown";
 private final Handler handler=new Handler();
 private final Runnable update=new Runnable(){public void run(){
  SharedPreferences preferences=ReportService.prefs(MainActivity.this);
  boolean enabled=preferences.getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls();
  if(automaticUpdates.isChecked()!=enabled){refreshingUpdates=true;try{automaticUpdates.setChecked(enabled);}finally{refreshingUpdates=false;}}
  peerSetupStatus.setText(preferences.getString("peer_status","Standalone sync is not installed"));
  appUpdateStatus.setText(preferences.getString("update_status",""));
  String text=preferences.getString("clipboard_status","Clipboard sharing is off");
  if(preferences.contains("token")||preferences.getBoolean("enabled",false)||preferences.getBoolean("termux",false))text=preferences.getString("status","Ready to connect")+"\n"+preferences.getString("termux_status","")+"\n"+text;
  status.setText(text);
  renderSyncStatus();
  handler.postDelayed(this,2000);
 }};
 @Override public void onCreate(Bundle state){
  super.onCreate(state);
  LinearLayout layout=new LinearLayout(this);layout.setOrientation(1);layout.setPadding(24,28,24,20);layout.setBackgroundColor(Color.rgb(246,248,252));
  ScrollView scroll=new ScrollView(this);scroll.addView(layout);setContentView(scroll);
  TextView title=new TextView(this);title.setText("Syncslop Reporter");title.setTextSize(26);title.setTextColor(Color.rgb(23,50,77));layout.addView(title);
  try{installedVersion=getPackageManager().getPackageInfo(getPackageName(),0).versionName;}catch(PackageManager.NameNotFoundException ignored){}
  TextView version=new TextView(this);version.setText("Version "+installedVersion);version.setTextSize(14);layout.addView(version);
  addSyncStatusCard(layout);
  TextView clipboardTitle=new TextView(this);clipboardTitle.setText("Shared clipboard");clipboardTitle.setTextSize(21);clipboardTitle.setPadding(0,20,0,8);layout.addView(clipboardTitle);
  TextView clipboardInfo=new TextView(this);clipboardInfo.setText("Copy on your laptop and paste here. To send phone text, tap Send clipboard or share text to Syncslop. Text only, up to 8 KiB; transfers expire after two minutes.");layout.addView(clipboardInfo);
  Switch clipboardSwitch=new Switch(this);clipboardSwitch.setText("Share clipboard with laptop");clipboardSwitch.setChecked(ClipboardSync.enabled(this));layout.addView(clipboardSwitch);
  clipboardSwitch.setOnCheckedChangeListener((button,checked)->{
   if(checked&&!ReportService.prefs(this).contains("token")){clipboardSwitch.setChecked(false);message("Connect existing dashboard reporting first.");return;}
   ReportService.prefs(this).edit().putBoolean("clipboard_enabled",checked).apply();
   if(checked)startReporting();
   ClipboardSync.executor.execute(()->ClipboardSync.tick(getApplicationContext()));
  });
  button(layout,"Send clipboard",()->ClipboardSync.sendFrom(this));
  TextView peerTitle=new TextView(this);peerTitle.setText("Sync your devices");peerTitle.setTextSize(21);layout.addView(peerTitle);
  TextView peerInfo=new TextView(this);peerInfo.setText("Install once, then connect and pair devices on the local page. Start in a new folder; your existing worker stays in place.");layout.addView(peerInfo);
  button(layout,"Install standalone sync",this::installPeer);
  peerSetupStatus=new TextView(this);layout.addView(peerSetupStatus);
  button(layout,"Choose peer data folder",()->{Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);startActivityForResult(picker,13);});
  peerFolder=new TextView(this);showPeerFolder();layout.addView(peerFolder);
  button(layout,"Open local page",()->peerAction("open"));
  LinearLayout advanced=new LinearLayout(this);advanced.setOrientation(1);advanced.setVisibility(android.view.View.GONE);
  button(layout,"More controls",()->advanced.setVisibility(advanced.getVisibility()==android.view.View.GONE?android.view.View.VISIBLE:android.view.View.GONE));layout.addView(advanced);
  peerMetadata=new EditText(this);peerMetadata.setSingleLine(true);peerMetadata.setHint("Signed update channel (optional HTTPS)");peerMetadata.setText(ReportService.prefs(this).getString("peer_metadata_url",""));advanced.addView(peerMetadata);
  button(advanced,"Start sync",()->peerAction("start"));
  button(advanced,"Stop sync",()->peerAction("stop"));
  button(advanced,"Sync status",()->peerAction("status"));
  button(advanced,"Repair Termux access",()->{ReportService.prefs(this).edit().putBoolean("peer_access_recheck",true).apply();installPeer();});
  button(advanced,"Check signed update",()->peerAction("check_update"));
  button(advanced,"Install signed update",()->new AlertDialog.Builder(this).setMessage("Install a verified sync update and restart? Device state and held approvals stay in place.").setPositiveButton("Update",(d,w)->peerAction("update")).setNegativeButton("Cancel",null).show());
  button(advanced,"Restore previous release",()->new AlertDialog.Builder(this).setMessage("Restore the previous source release while keeping current device state?").setPositiveButton("Restore",(d,w)->peerAction("rollback")).setNegativeButton("Cancel",null).show());
  LinearLayout legacy=new LinearLayout(this);legacy.setOrientation(1);legacy.setVisibility(android.view.View.GONE);
  button(layout,"Existing dashboard reporting",()->legacy.setVisibility(legacy.getVisibility()==android.view.View.GONE?android.view.View.VISIBLE:android.view.View.GONE));layout.addView(legacy);
  TextView intro=new TextView(this);intro.setText("Connect once. See your phone in your private dashboard. Reports are sent once a minute.");intro.setTextSize(16);intro.setPadding(0,12,0,20);legacy.addView(intro);
  server=new EditText(this);server.setSingleLine(true);server.setHint("Dashboard address");server.setText(ReportService.prefs(this).getString("server",""));legacy.addView(server);
  code=new EditText(this);code.setSingleLine(true);code.setHint("Setup code from the dashboard");legacy.addView(code);
  if(getIntent().getData()!=null&&"syncslop".equals(getIntent().getData().getScheme())){
   String s=getIntent().getData().getQueryParameter("server"),c=getIntent().getData().getQueryParameter("code");if(s!=null)server.setText(s);if(c!=null)code.setText(c);
  }
  button(legacy,"Connect phone",()->connect());
  button(legacy,"Start reporting",()->startReporting());
  button(legacy,"Stop reporting",()->{ReportService.prefs(this).edit().putBoolean("enabled",false).putString("status","Reporting stopped").apply();stopService(new Intent(this,ReportService.class));});
  button(legacy,"Open dashboard",this::openDashboard);
  TextView termux=new TextView(this);termux.setText("Include your existing sync worker");termux.setTextSize(19);termux.setPadding(0,24,0,8);legacy.addView(termux);
  TextView explanation=new TextView(this);explanation.setText("Select the Termux home folder itself and tap Use this folder. There is no need to find .ssh or any file inside it. Setup opens Termux briefly; return here with Back, even if it shows an old sftp> prompt. The collector runs separately.");legacy.addView(explanation);
  button(legacy,"Enable Termux process reporting",()->{
   ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).apply();
   try{getPackageManager().getPackageInfo("com.termux",0);
    if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},2);
    else chooseHome();
   }catch(Exception e){message("Termux is not installed or not visible to the reporter.");}
  });
  TextView updateTitle=new TextView(this);updateTitle.setText("App updates");updateTitle.setTextSize(19);updateTitle.setPadding(0,24,0,8);legacy.addView(updateTitle);
  TextView updateInfo=new TextView(this);updateInfo.setText("Updates come from your dashboard and must have this app's signing key. Android may still ask you to confirm an install.");legacy.addView(updateInfo);
  automaticUpdates=new Switch(this);automaticUpdates.setText("Automatic signed app updates");automaticUpdates.setChecked(ReportService.prefs(this).getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls());legacy.addView(automaticUpdates);
  automaticUpdates.setOnCheckedChangeListener((button,checked)->{
   if(refreshingUpdates)return;
   if(checked&&!getPackageManager().canRequestPackageInstalls()){
    automaticUpdates.setChecked(false);
    new AlertDialog.Builder(this).setMessage("Allow updates from Syncslop in Android's next screen, then return with Back.")
     .setPositiveButton("Open Android settings",(dialog,which)->startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),8))
     .setNegativeButton("Cancel",null).show();
   }else{ReportService.prefs(this).edit().putBoolean("auto_updates",checked).putString("update_status",checked?"Automatic updates enabled":"Automatic updates disabled").apply();if(checked)Updater.check(this,true);}
  });
  button(legacy,"Check app update",()->Updater.check(this,true));
  appUpdateStatus=new TextView(this);legacy.addView(appUpdateStatus);
  status=new TextView(this);status.setTextSize(14);status.setPadding(0,24,0,0);layout.addView(status);
  if(getIntent().getData()!=null&&"dashboard".equals(getIntent().getData().getHost()))handler.post(this::openDashboard);
  if(Intent.ACTION_SEND.equals(getIntent().getAction())&&"text/plain".equals(getIntent().getType())){CharSequence shared=getIntent().getCharSequenceExtra(Intent.EXTRA_TEXT);if(shared!=null)ClipboardSync.send(this,shared.toString());}
 }
 private int dp(int value){return Math.round(value*getResources().getDisplayMetrics().density);}
 private void addSyncStatusCard(LinearLayout layout){
  LinearLayout card=new LinearLayout(this);card.setOrientation(1);card.setPadding(dp(16),dp(16),dp(16),dp(16));
  syncCardBackground=new android.graphics.drawable.GradientDrawable();syncCardBackground.setCornerRadius(dp(14));card.setBackground(syncCardBackground);
  LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(-1,-2);size.setMargins(0,dp(16),0,dp(8));layout.addView(card,size);
  TextView heading=new TextView(this);heading.setText("SYNC STATUS");heading.setTextSize(12);heading.setTextColor(Color.rgb(65,83,104));card.addView(heading);
  syncTitle=new TextView(this);syncTitle.setTextSize(22);syncTitle.setTypeface(null,android.graphics.Typeface.BOLD);syncTitle.setPadding(0,dp(6),0,dp(6));card.addView(syncTitle);
  syncDetail=new TextView(this);syncDetail.setTextSize(16);syncDetail.setTextColor(Color.rgb(23,50,77));card.addView(syncDetail);
  syncFacts=new TextView(this);syncFacts.setTextSize(14);syncFacts.setTextColor(Color.rgb(65,83,104));syncFacts.setPadding(0,dp(12),0,0);card.addView(syncFacts);
  issueToggle=new Button(this);card.addView(issueToggle);
  issueToggle.setOnClickListener(view->{showIssues=!showIssues;renderSyncIssues(ReportService.currentSyncStatus(this));});
  issueDetails=new TextView(this);issueDetails.setTextSize(15);issueDetails.setTextIsSelectable(true);card.addView(issueDetails);
  renderSyncStatus();
 }
 private void renderSyncStatus(){
  SyncStatus value=ReportService.currentSyncStatus(this);
  int accent=Color.rgb(65,83,104),background=Color.WHITE;
  if("up_to_date".equals(value.state)){accent=Color.rgb(24,105,66);background=Color.rgb(235,247,239);}
  else if("syncing".equals(value.state)){accent=Color.rgb(28,84,155);background=Color.rgb(234,243,255);}
  else if("attention".equals(value.state)||"retrying".equals(value.state)){accent=Color.rgb(137,74,10);background=Color.rgb(255,246,229);}
  syncCardBackground.setColor(background);syncCardBackground.setStroke(dp(1),accent);
  syncTitle.setTextColor(accent);syncTitle.setText(displayText(value.title.isEmpty()?SyncStatus.label(value.state):value.title,160));
  syncDetail.setText(displayText(value.detail,1200));
  StringBuilder facts=new StringBuilder();
  if(value.hasSample){
   if(value.relay!=null){
    SyncStatus.Relay relay=value.relay;
    facts.append("Sync mode · ").append("active".equals(relay.mode)?"Active":"Lazy");
    facts.append("\nPhone queue · ").append(relay.waiting).append(" files · ")
     .append(android.text.format.Formatter.formatFileSize(this,relay.queuedBytes));
    facts.append("\nVerified on VPS · ").append(relay.saved).append(" files · ")
     .append(android.text.format.Formatter.formatFileSize(this,relay.savedBytes)).append(" of ")
     .append(android.text.format.Formatter.formatFileSize(this,relay.capacity));
    if("ready".equals(relay.state))facts.append("\nVPS space reserved. Sending when the worker checks in.");
    if("waiting_space".equals(relay.state))facts.append("\nWaiting for VPS space. Queued files are on this phone.");
    if("paused".equals(relay.state))facts.append("\nQueued files are in a paused folder.");
    if(relay.oversized>0)facts.append("\n").append(relay.oversized).append(" files exceed the VPS limit.");
    if(relay.saved>0&&!value.laptopOnline)facts.append("\nThe VPS will hold these files while the laptop is offline.");
    facts.append("\n\n");
   }
   facts.append(value.checks());
   facts.append("\nPhone: ").append(value.phoneOnline?"online":"offline").append(" · Laptop: ").append(value.laptopOnline?"online":"offline");
   if(value.lastSuccessAt!=null)facts.append("\nLast successful sync: ").append(java.text.DateFormat.getDateTimeInstance(java.text.DateFormat.SHORT,java.text.DateFormat.SHORT).format(new java.util.Date(value.lastSuccessAt*1000)));
   for(SyncStatus.Collection collection:value.collections){
    facts.append("\n\n").append(displayText(collection.name,120)).append(" · ").append(SyncStatus.label(collection.state));
    facts.append("\nPending checks: ").append(collection.pendingChecks).append(" · Retrying paths: ").append(collection.retryingPaths);
    if(collection.lastError!=null&&!collection.lastError.equals(value.detail))
     facts.append("\n").append(displayText(collection.lastError,300));
   }
  }
  syncFacts.setText(facts.toString());syncFacts.setVisibility(value.hasSample?android.view.View.VISIBLE:android.view.View.GONE);
  renderSyncIssues(value);
 }
 private void renderSyncIssues(SyncStatus status){
  boolean available=status.hasSample&&(!status.issues.isEmpty()||status.moreIssues);
  issueToggle.setVisibility(available?android.view.View.VISIBLE:android.view.View.GONE);
  issueDetails.setVisibility(available&&showIssues?android.view.View.VISIBLE:android.view.View.GONE);
  if(!available||!showIssues){
   issueDetails.setText("");
   issueToggle.setText("Show file operations");
   return;
  }
  issueToggle.setText("Hide file operations");
  StringBuilder detail=new StringBuilder();
  for(SyncIssue issue:status.issues){
   if(detail.length()>0)detail.append("\n\n");
   detail.append(issue.direction()).append("\n").append(issue.collection).append(" / ").append(issue.path)
    .append("\n").append(issue.reason());
   if(!issue.related.isEmpty())detail.append("\nRemaining file · ").append(issue.related);
   if(issue.bytes>0)detail.append("\n").append(android.text.format.Formatter.formatFileSize(this,issue.bytes));
   if(issue.attempts>1)detail.append(" · ").append(issue.attempts).append(" attempts");
   detail.append("\n").append(issue.nextStep());
  }
  if(status.moreIssues){
   if(detail.length()>0)detail.append("\n\n");
   detail.append("Some additional paths are omitted or unavailable.");
  }
  String text=detail.toString();
  if(!text.contentEquals(issueDetails.getText()))issueDetails.setText(text);
 }
 private static String displayText(String text,int limit){
  String safe=text.replaceAll("[\\p{Cntrl}&&[^\\n\\t]]"," ");
  return safe.length()>limit?safe.substring(0,limit)+"…":safe;
 }
 private void showPeerFolder(){String path=ReportService.prefs(this).getString("peer_data_root","");peerFolder.setText(path.isEmpty()?"Data folder: new Syncslop-peer folder in Termux":"Data folder: "+new java.io.File(path).getName());}
 private void installPeer(){
  savePeerOptions();
  try{
   if(!PeerTermuxAccess.supported(getPackageManager().getPackageInfo("com.termux",0).versionName)){message("Install Termux 0.109 or newer from its official source, then return here.");return;}
   ReportService.prefs(this).edit().putBoolean("peer_install_pending",true).apply();
   if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},12);
   else continuePeerInstall();
  }catch(Exception error){message("Install Termux from its official source, then return here to finish setup.");}
 }
 private void continuePeerInstall(){
  SharedPreferences prefs=ReportService.prefs(this);
  if(prefs.getBoolean("peer_access_recheck",false)||!(prefs.getBoolean("peer_access_ready",false)||prefs.getBoolean("termux",false))){
   ReportService.prefs(this).edit().putBoolean("peer_access_pending",true).apply();chooseHome();
  }else peerAction("prepare");
 }
 private void savePeerOptions(){ReportService.prefs(this).edit().putString("peer_metadata_url",peerMetadata.getText().toString().trim()).apply();}
 private void peerAction(String action){savePeerOptions();new Thread(()->{try{PeerTermuxAccess.send(this,action);}catch(Exception e){String failure="Sync setup could not start ("+e.getClass().getSimpleName()+"). Tap Install standalone sync to enable Termux access.";ReportService.prefs(this).edit().putLong("peer_running_until",0).putString("peer_status",failure).apply();runOnUiThread(()->message(failure));}}).start();}
 void openPeerPage(String url){startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(url)));}
 private void openDashboard(){
  final String address=ReportService.prefs(this).contains("token")?ReportService.prefs(this).getString("server",""):server.getText().toString();
  new Thread(()->{try{
   String destination=Net.server(address);
   if(ReportService.prefs(this).contains("token")){
    JSONObject ticket=Net.post(destination,"/api/web-ticket",new JSONObject(),ReportService.prefs(this).getString("token",null));
    destination+="/#login="+ticket.getString("ticket");
   }
   final String url=destination;
   runOnUiThread(()->startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(url))));
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 private void button(LinearLayout layout,String label,Runnable action){Button b=new Button(this);b.setText(label);layout.addView(b);b.setOnClickListener(v->action.run());}
 private void message(String text){new AlertDialog.Builder(this).setMessage(text).setPositiveButton("OK",null).show();}
 private void connect(){
  final String enteredServer=server.getText().toString(),enteredCode=code.getText().toString().trim();
  new Thread(()->{try{
   String address=Net.server(enteredServer);JSONObject request=new JSONObject();request.put("code",enteredCode);
   JSONObject result=Net.post(address,"/api/enroll",request,null);
   if(!"phone".equals(result.getString("device")))throw new IOException("Get a phone setup code from the dashboard.");
   ReportService.prefs(this).edit().putString("server",address).putString("token",result.getString("token")).putString("status","Phone connected").commit();
   runOnUiThread(()->{code.setText("");startReporting();});
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 private void startReporting(){
  if(!ReportService.prefs(this).contains("token")){message("Use Connect phone first.");return;}
  if(Build.VERSION.SDK_INT>=33&&checkSelfPermission("android.permission.POST_NOTIFICATIONS")!=PackageManager.PERMISSION_GRANTED){requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},1);return;}
  ReportService.prefs(this).edit().putBoolean("enabled",true).apply();
  try{startForegroundService(new Intent(this,ReportService.class));}catch(Exception e){message(e.getMessage());}
 }
 @Override public void onRequestPermissionsResult(int request,String[] permissions,int[] granted){
  super.onRequestPermissionsResult(request,permissions,granted);
  if(request==1&&granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)startReporting();
  if(request==12){if(granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)continuePeerInstall();else ReportService.prefs(this).edit().putBoolean("peer_install_pending",false).apply();}
  if(request==2&&granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)chooseHome();
 }
 private void chooseHome(){Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI,DocumentsContract.buildDocumentUri("com.termux.documents","/data/data/com.termux/files/home"));startActivityForResult(picker,3);}
 private Uri child(Uri tree,Uri parent,String wanted) throws Exception{
  Uri children=DocumentsContract.buildChildDocumentsUriUsingTree(tree,DocumentsContract.getDocumentId(parent));
  try(Cursor cursor=getContentResolver().query(children,new String[]{DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_DISPLAY_NAME},null,null,null)){
   while(cursor!=null&&cursor.moveToNext())if(wanted.equals(cursor.getString(1)))return DocumentsContract.buildDocumentUriUsingTree(tree,cursor.getString(0));
  }return null;
 }
 @Override protected void onActivityResult(int request,int result,Intent data){
  super.onActivityResult(request,result,data);
  if(request==8){if(getPackageManager().canRequestPackageInstalls())automaticUpdates.setChecked(true);else message("Updates remain off. You can enable them later.");return;}
  if(request==13&&result==RESULT_OK&&data!=null){
   Uri selected=data.getData();if(selected==null)return;
   String path="",id=DocumentsContract.getTreeDocumentId(selected);
   if("com.termux.documents".equals(selected.getAuthority())&&id.startsWith("/"))path=id;
   else if("com.android.externalstorage.documents".equals(selected.getAuthority())){
    String[] parts=id.split(":",2);
    if(parts.length==2&&parts[0].equals("primary"))path="/storage/emulated/0/"+parts[1];
    else if(parts.length==2&&parts[0].matches("[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}"))path="/storage/"+parts[0]+"/"+parts[1];
   }
   if(path.isEmpty()||java.util.Arrays.asList(path.split("/")).contains("..")){message("Choose a shared-storage, SD-card, or Termux folder. Termux must also have write access; the installer checks it.");return;}
   ReportService.prefs(this).edit().putString("peer_data_root",path).apply();showPeerFolder();message("Selected peer data folder. Install checks Termux write access and requires an empty destination.");return;
  }
  if(request!=3||result!=RESULT_OK||data==null)return;
  final Uri tree=data.getData();
  if(tree==null||!"com.termux.documents".equals(tree.getAuthority())||!"/data/data/com.termux/files/home".equals(DocumentsContract.getTreeDocumentId(tree))){message("Choose the home folder under Termux in the folder picker.");return;}
  new Thread(()->{try{
   Uri home=DocumentsContract.buildDocumentUriUsingTree(tree,DocumentsContract.getTreeDocumentId(tree));
   Uri dot=child(tree,home,".termux");if(dot==null)dot=DocumentsContract.createDocument(getContentResolver(),home,DocumentsContract.Document.MIME_TYPE_DIR,".termux");
   Uri properties=child(tree,dot,"termux.properties");String existing="";
   if(properties!=null){try(InputStream input=getContentResolver().openInputStream(properties)){ByteArrayOutputStream bytes=new ByteArrayOutputStream();byte[] buffer=new byte[4096];int n;while((n=input.read(buffer))!=-1){bytes.write(buffer,0,n);if(bytes.size()>65536)throw new IOException("Termux settings are unexpectedly large");}existing=bytes.toString("UTF-8");}}
   else properties=DocumentsContract.createDocument(getContentResolver(),dot,"text/plain","termux.properties");
   String updated=existing.replaceAll("(?m)^\\s*allow-external-apps\\s*=.*$", "allow-external-apps = true");
   if(!java.util.regex.Pattern.compile("(?m)^\\s*allow-external-apps\\s*=\\s*true\\s*$").matcher(updated).find())updated+="\nallow-external-apps = true\n";
   if(!updated.equals(existing)){
    if(!existing.isEmpty()&&child(tree,dot,"termux.properties.before-syncslop")==null){Uri backup=DocumentsContract.createDocument(getContentResolver(),dot,"text/plain","termux.properties.before-syncslop");try(OutputStream out=getContentResolver().openOutputStream(backup,"wt")){out.write(existing.getBytes(StandardCharsets.UTF_8));}}
    try(OutputStream out=getContentResolver().openOutputStream(properties,"wt")){out.write(updated.getBytes(StandardCharsets.UTF_8));}
   }
   final boolean peerAccess=ReportService.prefs(this).getBoolean("peer_access_pending",false);
   if(peerAccess)ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).putBoolean("peer_access_ready",true).putBoolean("peer_access_recheck",false).putString("peer_status","Termux access enabled. Preparing standalone sync…").apply();
   else ReportService.prefs(this).edit().putBoolean("termux",true).putString("termux_status","Termux access enabled. Collecting processes…").apply();
   // Termux caches this property and accepts its reload broadcast only while visible.
   runOnUiThread(()->{
    Intent open=getPackageManager().getLaunchIntentForPackage("com.termux");
    if(open==null){message("Open Termux once, then return to Syncslop.");return;}
    startActivity(open);
    new Thread(()->{try{
     Thread.sleep(1500);
     Intent reload=new Intent("com.termux.app.reload_style");reload.setPackage("com.termux");
     reload.putExtra("com.termux.app.TermuxActivity.EXTRA_RECREATE_ACTIVITY",false);sendBroadcast(reload);
     Thread.sleep(500);if(peerAccess)PeerTermuxAccess.send(this,"prepare");else TermuxAccess.collect(this);
    }catch(Exception e){ReportService.prefs(this).edit().putString("termux_status",e.getMessage()).apply();}}).start();
   });
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 @Override protected void onResume(){super.onResume();PeerTermuxResult.foreground=new java.lang.ref.WeakReference<>(this);handler.post(update);}
 @Override protected void onPause(){PeerTermuxResult.foreground.clear();handler.removeCallbacks(update);super.onPause();}
}
