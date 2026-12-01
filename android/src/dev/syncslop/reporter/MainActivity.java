package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.*;
import android.provider.*;
import android.database.Cursor;
import android.view.View;
import android.widget.*;
import org.json.*;
import java.io.*;
import java.nio.charset.StandardCharsets;

public class MainActivity extends Activity {
 private EditText server,code,peerMetadata;
 private static final String TERMUX_PERMISSION="com.termux.permission.RUN_COMMAND";
 private static final String TERMUX_SITE="https://github.com/termux/termux-app#installation";
 private SharedPreferences preferences;
 AppAppearance appearance;
 private final java.util.Map<String, LinearLayout> settingsPages=new java.util.HashMap<>();
 private final java.util.Map<String, String> settingsTitles=new java.util.HashMap<>();
 String detailKey="", detailTitle="", detailParent="home";
 boolean detailExisting;
 private LinearLayout legacy;
 private PeerScreen peerScreen;
 private NativePeerControls nativeControls;
 private String screen, beforeSettings;
 private long lastManualRefresh;
 private long lastVisibleCheck;
 private String dispatchingAction="";
 private boolean requestedResumeCheck;
 private final SharedPreferences.OnSharedPreferenceChangeListener peerChanges=(prefs,key)->{
  if("peer_native_receipt".equals(key))nativeControls.received();
  if(key!=null&&key.startsWith("peer_")&&peerScreen!=null)peerScreen.refresh();
 };
 private TextView peerFolder;
 private TextView status, reportingStatus, updateStatus, engineStatus;
 private TextView syncTitle,syncDetail,syncFacts,issueDetails,clipboardStatus;
 private Button issueToggle;
 private Switch shareClipboard;
 private boolean showIssues;
 private Switch automaticUpdates;
 private boolean refreshingUpdates;
 private String installedVersion="unknown";
 private final Handler handler=new Handler();
 private final Runnable update=new Runnable(){public void run(){
  SharedPreferences preferences=ReportService.prefs(MainActivity.this);
  boolean enabled=UpdateChoice.BUILTIN.equals(preferences.getString("update_mode",UpdateChoice.MANUAL))&&preferences.getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls();
  if(automaticUpdates.isChecked()!=enabled){refreshingUpdates=true;try{automaticUpdates.setChecked(enabled);}finally{refreshingUpdates=false;}}
  String text=preferences.getString("peer_status","Standalone sync is not installed");
  if(!text.contentEquals(status.getText()))status.setText(text);
  int engineVersion=NativePeerControls.json(preferences.getString("peer_overview","{}")).optInt("engine_version");
  String engine=engineVersion>0?"Installed version "+engineVersion+"\n"+text:text;
  if(!engine.contentEquals(engineStatus.getText()))engineStatus.setText(engine);
  String reporting=preferences.getString("status","Ready to connect")+"\n"+preferences.getString("termux_status","");
  if(!reporting.contentEquals(reportingStatus.getText()))reportingStatus.setText(reporting);
  String update=preferences.getString("update_status","");
  if(!update.contentEquals(updateStatus.getText()))updateStatus.setText(update);
  String clipboard=preferences.getString("clipboard_status","Clipboard sharing is off");
  if(!clipboard.contentEquals(clipboardStatus.getText()))clipboardStatus.setText(clipboard);
  if(syncTitle.isShown())renderSyncStatus();
  if(peerScreen!=null)peerScreen.refresh();
  nativeControls.poll();
  long now=SystemClock.elapsedRealtime();
  if(now-lastVisibleCheck>=15000&&PeerScreen.isStatusPage(screen)
    &&preferences.getBoolean("peer_enabled",false)&&!peerBusy()&&!nativeControls.pending()){
   lastVisibleCheck=now;
   checkPeerStatus(false);
  }
  handler.postDelayed(this,2000);
 }};
 @Override public void onCreate(Bundle state){
  preferences=ReportService.prefs(this);
  if(!preferences.contains("update_mode")&&preferences.getBoolean("auto_updates",false))
   preferences.edit().putString("update_mode",UpdateChoice.BUILTIN).apply();
  appearance=new AppAppearance(this,preferences);
  super.onCreate(state);
  if(Build.VERSION.SDK_INT>=30)getWindow().setDecorFitsSystemWindows(false);
  int bars=View.SYSTEM_UI_FLAG_LAYOUT_STABLE|View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN|View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
  if(!appearance.dark)bars|=View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR|View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
  getWindow().getDecorView().setSystemUiVisibility(bars);
  if(Build.VERSION.SDK_INT>=29)getWindow().setNavigationBarContrastEnforced(false);
  String defaultScreen="home";
  screen=state==null?defaultScreen:state.getString("screen",defaultScreen);
  beforeSettings=state==null?defaultScreen:state.getString("before_settings",defaultScreen);
  if(state!=null){
   detailKey=state.getString("detail_key","");
   detailTitle=state.getString("detail_title","");
   detailParent=state.getString("detail_parent","home");
   detailExisting=state.getBoolean("detail_existing");
  }
  nativeControls=new NativePeerControls(this,preferences);
  buildSettings();
  showPeerScreen(screen);
  if(getIntent().getData()!=null&&"pair".equals(getIntent().getData().getHost())){
   showPeerScreen("settings.connection");server.requestFocus();
  }
  if(getIntent().getData()!=null&&"dashboard".equals(getIntent().getData().getHost()))handler.post(this::openDashboard);
  if(state==null&&Intent.ACTION_SEND.equals(getIntent().getAction())&&"text/plain".equals(getIntent().getType())){
   CharSequence shared=getIntent().getCharSequenceExtra(Intent.EXTRA_TEXT);
   if(shared!=null)ClipboardSync.send(this,shared.toString());
  }
 }

 private void buildSettings(){
  LinearLayout layout=settingsCategory("settings","Settings");
  int padding=Math.round(16*getResources().getDisplayMetrics().density);
  try{installedVersion=getPackageManager().getPackageInfo(getPackageName(),0).versionName;}catch(PackageManager.NameNotFoundException ignored){}
  settingsHeading(layout,"General");
  LinearLayout style=settingsLink(layout,"appearance","Appearance");
  style.addView(PeerScreen.actionRow(this,"Theme",appearance.theme.label,()->chooseAppearance(true)));
  style.addView(PeerScreen.actionRow(this,"Accent color",appearance.color.label,()->chooseAppearance(false)));
  readingOption(style,"Higher text contrast",AppAppearance.CONTRAST_KEY,appearance.highContrast);
  readingOption(style,"Larger small text",AppAppearance.LARGE_TEXT_KEY,appearance.largeText);
  LinearLayout sync=settingsLink(layout,"sync","Synchronization");
  button(sync,"Start sync",()->peerAction("start"));
  button(sync,"Stop sync",()->peerAction("stop"));
  button(sync,"Check device status",()->checkPeerStatus(true));
  LinearLayout connectivity=settingsLink(layout,"connectivity","Connectivity");
  button(connectivity,"Devices",()->showPeerScreen("devices"));
  LinearLayout connection=settingsLink(connectivity,"connection","Private server");
  settingsHeading(layout,"Features");
  addFeatureSettings(layout);
  button(layout,"Notifications",()->startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
    .putExtra(Settings.EXTRA_APP_PACKAGE,getPackageName())));
  settingsHeading(layout,"System");
  LinearLayout updates=settingsLink(layout,"updates","Updates");
  LinearLayout advanced=settingsLink(layout,"diagnostics","Diagnostics");
  LinearLayout about=settingsLink(layout,"about","About Syncslop");
  settingsHeading(advanced,"Engine access");
  button(advanced,"Choose setup data folder",()->{Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);startActivityForResult(picker,13);});
  peerFolder=new TextView(this);showPeerFolder();advanced.addView(peerFolder);
  peerMetadata=new EditText(this);peerMetadata.setSingleLine(true);peerMetadata.setHint("Signed update channel (optional HTTPS)");peerMetadata.setText(ReportService.prefs(this).getString("peer_metadata_url",""));advanced.addView(peerMetadata);
  button(advanced,"Repair Termux access",()->{ReportService.prefs(this).edit().putBoolean("peer_access_recheck",true).apply();installPeer();});
  button(advanced,"Check signed update",()->peerAction("check_update"));
  button(advanced,"Install signed update",()->new AlertDialog.Builder(this).setMessage("Install a verified sync update and restart? Device state and held approvals stay in place.").setPositiveButton("Update",(d,w)->peerAction("update")).setNegativeButton("Cancel",null).show());
  button(advanced,"Restore previous release",()->new AlertDialog.Builder(this).setMessage("Restore the previous source release while keeping current device state?").setPositiveButton("Restore",(d,w)->peerAction("rollback")).setNegativeButton("Cancel",null).show());
  legacy=connection;
  TextView intro=new TextView(this);intro.setText("Connect this phone to your private dashboard.");intro.setTextSize(16);intro.setPadding(0,12,0,20);legacy.addView(intro);
  server=new EditText(this);server.setSingleLine(true);server.setHint("Dashboard address");server.setText(ReportService.prefs(this).getString("server",""));legacy.addView(server);
  code=new EditText(this);code.setSingleLine(true);code.setHint("Setup code from the dashboard");legacy.addView(code);
  if(getIntent().getData()!=null&&"syncslop".equals(getIntent().getData().getScheme())){
   String s=getIntent().getData().getQueryParameter("server"),c=getIntent().getData().getQueryParameter("code");if(s!=null)server.setText(s);if(c!=null)code.setText(c);
  }
  button(legacy,"Connect phone",()->connect());
  button(legacy,"Start reporting",()->startReporting());
  button(legacy,"Stop reporting",()->{ReportService.prefs(this).edit().putBoolean("enabled",false).putString("status","Reporting stopped").apply();stopService(new Intent(this,ReportService.class));});
  button(legacy,"Open dashboard",this::openDashboard);
  TextView termux=new TextView(this);termux.setText("Include your existing sync worker");termux.setTextSize(16);termux.setPadding(0,24,0,8);legacy.addView(termux);
  TextView explanation=new TextView(this);explanation.setText("Select the Termux home folder itself and tap Use this folder. There is no need to find .ssh or any file inside it. Setup opens Termux briefly; return here with Back, even if it shows an old sftp> prompt. The collector runs separately.");legacy.addView(explanation);
  button(legacy,"Enable Termux process reporting",()->{
   ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).apply();
   try{getPackageManager().getPackageInfo("com.termux",0);
    if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},2);
    else chooseHome();
   }catch(Exception e){message("Termux is not installed or not visible to the reporter.");}
  });
  reportingStatus=new TextView(this);legacy.addView(reportingStatus);
  LinearLayout live=settingsLink(advanced,"activity","Sync diagnostics");
  addLiveSyncDetails(live);
  settingsHeading(updates,"Application");
  updates.addView(PeerScreen.actionRow(this,"App version",installedVersion,()->showPeerScreen("settings.about")));
  settingsHeading(updates,"Update provider");
  Spinner modes=new Spinner(this);
  modes.setAdapter(new ArrayAdapter<String>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{"Manual", "External / Obtainium", "Built-in dashboard updater"}));
  String mode=ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL);
  modes.setSelection(UpdateChoice.EXTERNAL.equals(mode)?1:UpdateChoice.BUILTIN.equals(mode)?2:0);updates.addView(modes);
  modes.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener(){
   public void onNothingSelected(AdapterView<?> parent){}
   public void onItemSelected(AdapterView<?> parent,android.view.View view,int position,long id){
    String selected=position==1?UpdateChoice.EXTERNAL:position==2?UpdateChoice.BUILTIN:UpdateChoice.MANUAL;
    SharedPreferences prefs=ReportService.prefs(MainActivity.this);
    if(!selected.equals(prefs.getString("update_mode",UpdateChoice.MANUAL))){
     prefs.edit().putString("update_mode",selected).putBoolean("auto_updates",false).apply();
     Updater.cancel(MainActivity.this);
    }
   }
  });
  button(updates,"Open releases / Obtainium source",()->startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse("https://github.com/eldiegoveliz/syncslop/releases"))));
  automaticUpdates=new Switch(this);automaticUpdates.setText("Check automatically");automaticUpdates.setChecked(UpdateChoice.BUILTIN.equals(mode)&&ReportService.prefs(this).getBoolean("auto_updates",false));updates.addView(automaticUpdates);
  automaticUpdates.setOnCheckedChangeListener((button,checked)->{
   if(refreshingUpdates)return;
   if(checked&&!UpdateChoice.BUILTIN.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){automaticUpdates.setChecked(false);message("Select Built-in dashboard updater first.");return;}
   if(checked&&!getPackageManager().canRequestPackageInstalls()){
    automaticUpdates.setChecked(false);
    new AlertDialog.Builder(this).setMessage("Allow installs from Syncslop in Android settings, then return with Back.")
     .setPositiveButton("Open Android settings",(dialog,which)->startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),8))
     .setNegativeButton("Cancel",null).show();
   }else{if(!checked)Updater.cancel(this);ReportService.prefs(this).edit().putBoolean("auto_updates",checked).putString("update_status",checked?"Dashboard update checks enabled":"Automatic app checks disabled").apply();if(checked)Updater.check(this,false);}
  });
  button(updates,"Check for app updates",()->{
   if(UpdateChoice.EXTERNAL.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){message("Obtainium manages app updates. Use its check control or open Releases.");return;}
   if(!getPackageManager().canRequestPackageInstalls()){startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),9);return;}
   Updater.check(this,true);
  });
  updateStatus=new TextView(this);updates.addView(updateStatus);
  settingsHeading(updates,"Sync engine");
  engineStatus=new TextView(this);updates.addView(engineStatus);
  button(updates,"Check bundled engine version",()->peerAction("bundle_status"));
  button(updates,"Install bundled engine / retry",()->new AlertDialog.Builder(this).setMessage("Update the Termux engine when its current transfer batch finishes? Older engines need Stop sync first. Saved work resumes after restart.")
   .setPositiveButton("Update",(d,w)->{String pending=ReportService.prefs(this).getString("peer_update_request","");peerAction(pending.isEmpty()?"bundle_update":"resume_update");}).setNegativeButton("Cancel",null).show());
  Switch engineUpdates=new Switch(this);engineUpdates.setText("Keep engine matched");engineUpdates.setChecked(ReportService.prefs(this).getBoolean("peer_auto_update",false));updates.addView(engineUpdates);
  engineUpdates.setOnCheckedChangeListener((button,checked)->{ReportService.prefs(this).edit().putBoolean("peer_auto_update",checked).apply();if(checked)peerAction("bundle_status");});
  button(about,"License and notices",()->{try{message(new String(PeerTermuxAccess.asset(this,"NOTICE"),"UTF-8")+"\n\n"+new String(PeerTermuxAccess.asset(this,"LICENSE"),"UTF-8"));}catch(Exception error){message("GNU GPL version 3 only. See the source repository for LICENSE and NOTICE.");}});
  status=new TextView(this);status.setTextSize(appearance.smallSize());status.setPadding(0,24,0,0);advanced.addView(status);
  TextView version=new TextView(this);version.setText("Version "+installedVersion);version.setTextSize(appearance.smallSize());version.setTextColor(appearance.muted);
  version.setPadding(0,padding,0,0);about.addView(version);
  server.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_VARIATION_URI);
  server.setContentDescription("Dashboard address");
  code.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
  code.setContentDescription("Setup code from the dashboard");
  peerMetadata.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_VARIATION_URI);
  peerMetadata.setContentDescription("Signed update channel, optional HTTPS address");
  for(LinearLayout page:settingsPages.values())NativeUi.settings(this,page);
 }
 private void readingOption(LinearLayout page,String label,String key,boolean checked){
  android.widget.CheckBox box=new android.widget.CheckBox(this);
  box.setText(label);
  box.setChecked(checked);
  box.setTextSize(16);
  box.setTextColor(appearance.ink);
  box.setMinimumHeight(NativeUi.dp(box,48));
  box.setOnCheckedChangeListener((button,value)->{
   savePeerOptions();
   preferences.edit().putBoolean(key,value).apply();
   recreate();
  });
  page.addView(box);
 }

 private void chooseAppearance(boolean theme){
  CharSequence[] labels;
  String[] values;
  int selected;
  if(theme){
   AppAppearance.Theme[] options=AppAppearance.Theme.values();
   labels=new CharSequence[options.length];values=new String[options.length];
   for(int i=0;i<options.length;i++){labels[i]=options[i].label;values[i]=options[i].id;}
   selected=appearance.theme.ordinal();
  }else{
   AppAppearance.Accent[] options=AppAppearance.Accent.values();
   labels=new CharSequence[options.length];values=new String[options.length];
   for(int i=0;i<options.length;i++){labels[i]=options[i].label;values[i]=options[i].id;}
   selected=appearance.color.ordinal();
  }
  new AlertDialog.Builder(this).setTitle(theme?"Theme":"Accent color")
   .setSingleChoiceItems(labels,selected,(dialog,which)->{
    dialog.dismiss();
    if(which==selected)return;
    savePeerOptions();
    preferences.edit().putString(theme?AppAppearance.THEME_KEY:AppAppearance.COLOR_KEY,values[which]).apply();
    recreate();
   }).setNegativeButton("Cancel",null).show();
 }

 private void addLiveSyncDetails(LinearLayout layout){
  syncTitle=new TextView(this);syncTitle.setTextSize(22);layout.addView(syncTitle);
  syncDetail=new TextView(this);syncDetail.setTextColor(appearance.ink);layout.addView(syncDetail);
  syncFacts=new TextView(this);syncFacts.setTextColor(appearance.muted);layout.addView(syncFacts);
  issueToggle=PeerScreen.actionRow(this,"Show file operations","",()->{
   showIssues=!showIssues;renderSyncIssues(ReportService.currentSyncStatus(this));
  });
  layout.addView(issueToggle);
  issueDetails=new TextView(this);issueDetails.setTextIsSelectable(true);layout.addView(issueDetails);
 }
 private void renderSyncStatus(){
  SyncStatus value=ReportService.currentSyncStatus(this);
  syncTitle.setTextColor("attention".equals(value.state)||"retrying".equals(value.state)?appearance.attention:appearance.ink);
  syncTitle.setText(displayText(value.title.isEmpty()?SyncStatus.label(value.state):value.title,160));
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
 void enableClipboardSharing(){
  shareClipboard.setChecked(true);
  if(ClipboardSync.enabled(this))message("Clipboard sharing is on. Open the clipboard preview to send.");
 }
 private void showPeerFolder(){String path=ReportService.prefs(this).getString("peer_data_root","");peerFolder.setText(path.isEmpty()?"Data folder: new Syncslop-peer folder in Termux":"Data folder: "+new java.io.File(path).getName());}
 LinearLayout settingsCategory(String route,String title){
  LinearLayout page=PeerScreen.column(this);
  settingsPages.put(route,page);
  settingsTitles.put(route,title);
  return page;
 }
 LinearLayout settingsLink(LinearLayout parent,String id,String title){
  String route="settings."+id;
  button(parent,title,()->showPeerScreen(route));
  return settingsCategory(route,title);
 }
 void settingsHeading(LinearLayout parent,String label){
  TextView heading=new TextView(this);
  heading.setText(label);heading.setTextColor(appearance.muted);
  heading.setTextSize(appearance.smallSize());
  heading.setTypeface(android.graphics.Typeface.DEFAULT,android.graphics.Typeface.BOLD);
  if(Build.VERSION.SDK_INT>=28)heading.setAccessibilityHeading(true);
  heading.setPadding(4,Math.round(24*getResources().getDisplayMetrics().density),0,Math.round(4*getResources().getDisplayMetrics().density));
  parent.addView(heading);
 }
 private void addFeatureSettings(LinearLayout layout){
  LinearLayout clipboard=settingsLink(layout,"clipboard","Shared clipboard");
  shareClipboard=new Switch(this);
  shareClipboard.setText("Share clipboard with laptop");
  shareClipboard.setChecked(ClipboardSync.enabled(this));clipboard.addView(shareClipboard);
  shareClipboard.setOnCheckedChangeListener((button,checked)->{
   if(checked&&!preferences.contains("token")){shareClipboard.setChecked(false);message("Connect to your private server first.");return;}
   preferences.edit().putBoolean("clipboard_enabled",checked).apply();
   ClipboardSync.executor.execute(()->ClipboardSync.tick(getApplicationContext()));
  });
  clipboardStatus=new TextView(this);clipboard.addView(clipboardStatus);
 }
 LinearLayout settingsPage(String route){return settingsPages.getOrDefault(route,settingsPages.get("settings"));}
 View overviewAction(){return QuickClipboard.action(this);}
 String pageTitle(String route){
  if("folder.detail".equals(route)||"device.detail".equals(route))return detailTitle;
  return settingsTitles.getOrDefault(route,PeerScreen.screenTitle(route));
 }
 void openDetail(boolean folder,String key,String title,boolean existing){
  detailKey=key;detailTitle=title;detailExisting=existing;detailParent=screen;
  showPeerScreen(folder?"folder.detail":"device.detail");
 }
 private String parentPage(){
  if("folder.detail".equals(screen)||"device.detail".equals(screen))return detailParent;
  if("settings.activity".equals(screen))return "settings.diagnostics";
  if("settings.connection".equals(screen))return "settings.connectivity";
  if(screen.startsWith("settings."))return "settings";
  if("settings".equals(screen))return beforeSettings;
  return "home";
 }
 String backLabel(){return pageTitle(parentPage());}
 void goBack(){showPeerScreen(parentPage());}
 void showUpdates(){showPeerScreen("settings.updates");}
 void refreshExistingStatus(){
  if(preferences.getBoolean("enabled",false)){
   startService(new Intent(this,ReportService.class).setAction("dev.syncslop.reporter.REFRESH_STATUS"));
  }
 }
 void refreshStatusPage(){
  long now=SystemClock.elapsedRealtime();
  if(now-lastManualRefresh<1500)return;
  lastManualRefresh=now;
  if(peerScreen!=null)peerScreen.refresh();
  if(existingSync()!=null)refreshExistingStatus();
  if(preferences.getBoolean("peer_enabled",false))checkPeerStatus(false);
 }
 boolean manuallyRefreshing(){return lastManualRefresh>0&&SystemClock.elapsedRealtime()-lastManualRefresh<2000;}

 void showSettings(){
  showPeerScreen("settings");
 }

 void showPeerScreen(String destination){
  boolean pageChanged=!destination.equals(screen);
  PeerScreen.Dock dock=peerScreen==null?null:peerScreen.dock;
  if(PeerScreen.isSettings(screen)&&pageChanged)savePeerOptions();
  if(PeerScreen.isSettings(destination)&&!PeerScreen.isSettings(screen)&&PeerScreen.isRoot(screen))beforeSettings=screen;
  screen=destination;
  peerScreen=new PeerScreen(this,destination,dock);
  setContentView(peerScreen.root);
 }

 void chooseMode(String mode){
  preferences.edit().putString("peer_setup_mode",mode).putBoolean("peer_guide_pending",true).apply();
  if(preferences.getBoolean("peer_enabled",false)){
   showPeerScreen("devices");
   checkPeerStatus(false);
  }else showPeerScreen("install");
 }

 boolean hasTermux(){
  try{return PeerTermuxAccess.supported(getPackageManager().getPackageInfo("com.termux",0).versionName);}
  catch(PackageManager.NameNotFoundException error){return false;}
 }

 void beginSetup(){
  if(preferences.getBoolean("peer_enabled",false)){
   showPeerScreen("devices");
   checkPeerStatus(false);
   return;
  }
  if(!hasTermux()){
   try{startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(TERMUX_SITE)));}
   catch(ActivityNotFoundException error){message("Open github.com/termux/termux-app in your browser to get Termux.");}
   return;
  }
  installPeer();
 }

 private void installPeer(){
  savePeerOptions();
  if(!hasTermux()){message("Install or update Termux, then return to Syncslop.");return;}
  preferences.edit().putBoolean("peer_install_pending",true).putString("peer_status","").apply();
  if(checkSelfPermission(TERMUX_PERMISSION)!=PackageManager.PERMISSION_GRANTED)
   requestPermissions(new String[]{TERMUX_PERMISSION},12);
  else continuePeerInstall();
 }

 private void continuePeerInstall(){
  if(preferences.getBoolean("peer_access_recheck",false)||!(preferences.getBoolean("peer_access_ready",false)||preferences.getBoolean("termux",false))){
   preferences.edit().putBoolean("peer_access_pending",true).apply();chooseHome();
  }else peerAction("prepare");
 }
 private void savePeerOptions(){
  preferences.edit().putString("peer_metadata_url",peerMetadata.getText().toString().trim()).apply();
 }

 boolean peerBusy(){
  return !dispatchingAction.isEmpty()||preferences.getLong("peer_running_until",0)>System.currentTimeMillis();
 }

 String activePeerAction(){
  if(!dispatchingAction.isEmpty())return dispatchingAction;
  return peerBusy()?preferences.getString("peer_active_action",""):"";
 }

 boolean canCheckPeerStatus(){return hasTermux()&&checkSelfPermission(TERMUX_PERMISSION)==PackageManager.PERMISSION_GRANTED;}

 NativePeerControls nativeControls(){return nativeControls;}

 private final ExistingSyncView existingSyncView=new ExistingSyncView();
 JSONObject existingSync(){
  return existingSyncView.project(preferences.getString("server",""),preferences.getString("token",""),
    ReportService.currentSyncStatus(this));
 }

 void sendNative(String operation,String id,JSONObject args){
  if(peerBusy())return;
  dispatchingAction="native";
  if(peerScreen!=null)peerScreen.refresh();
  new Thread(()->{
   try{PeerTermuxAccess.send(this,"native",operation,id,args);}
   catch(Exception error){preferences.edit().putString("peer_native_receipt","{}").apply();}
   runOnUiThread(()->{
    dispatchingAction="";
    if(peerScreen!=null)peerScreen.refresh();
   });
  },"syncslop-local-control").start();
 }

 void checkPeerStatus(boolean manual){
  if(!canCheckPeerStatus()){
   if(manual)message("To check this phone, allow Syncslop to use Termux in Android settings. You can also use Repair Termux access in Settings.");
   return;
  }
  lastVisibleCheck=SystemClock.elapsedRealtime();
  peerAction("status");
 }

 private void peerAction(String action){
  if(peerBusy())return;
  if(PeerScreen.isSettings(screen))savePeerOptions();
  dispatchingAction=action;
  if(peerScreen!=null)peerScreen.refresh();
  new Thread(()->{
   String failure=null;
   try{PeerTermuxAccess.send(this,action);}
   catch(Exception error){
    if("status".equals(action))preferences.edit().putBoolean("peer_overview_failed",true).apply();
    else{
     failure="Could not complete this step. Open Termux once, return to Syncslop, then try again.";
     preferences.edit().putString("peer_status",failure).putBoolean("peer_install_pending",false).apply();
    }
   }
   final String messageText=failure;
   runOnUiThread(()->{
    dispatchingAction="";
    if(peerScreen!=null)peerScreen.refresh();
    if(messageText!=null&&PeerScreen.isSettings(screen))message(messageText);
   });
  },"syncslop-device-control").start();
 }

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
 private void button(LinearLayout layout,String label,Runnable action){layout.addView(PeerScreen.actionRow(this,label,"",action));}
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
  if(request==12){if(granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)continuePeerInstall();else {
   preferences.edit().putBoolean("peer_install_pending",false).putString("peer_status","Permission is needed to set up this phone. If Android no longer asks, open Syncslop’s permissions in Android settings.").apply();
   if(!shouldShowRequestPermissionRationale(TERMUX_PERMISSION)){
    new AlertDialog.Builder(this).setMessage("Allow Syncslop to use Termux commands in Android settings. Then return here to try again.")
     .setPositiveButton("Open app settings",(dialog,which)->startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,Uri.parse("package:"+getPackageName()))))
     .setNegativeButton("Later",null).show();
   }
  }}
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
  if(request==9){if(getPackageManager().canRequestPackageInstalls())Updater.check(this,true);return;}
  if(request==8){if(getPackageManager().canRequestPackageInstalls())automaticUpdates.setChecked(true);else message("Updates remain off. You can enable them later.");return;}
  if((request==13||request==NativePeerControls.CHOOSE_FOLDER)&&result==RESULT_OK&&data!=null){
   Uri selected=data.getData();if(selected==null)return;
   String path="",id=DocumentsContract.getTreeDocumentId(selected);
   if("com.termux.documents".equals(selected.getAuthority())&&id.startsWith("/"))path=id;
   else if("com.android.externalstorage.documents".equals(selected.getAuthority())){
    String[] parts=id.split(":",2);
    if(parts.length==2&&parts[0].equals("primary"))path="/storage/emulated/0/"+parts[1];
    else if(parts.length==2&&parts[0].matches("[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}"))path="/storage/"+parts[0]+"/"+parts[1];
   }
   if(path.isEmpty()||java.util.Arrays.asList(path.split("/")).contains("..")){message("Choose a folder under Internal storage, your SD card, or Termux.");return;}
   if(request==NativePeerControls.CHOOSE_FOLDER){nativeControls.folderChosen(path);return;}
   ReportService.prefs(this).edit().putString("peer_data_root",path).apply();showPeerFolder();message("Selected peer data folder. Install checks Termux write access and requires an empty destination.");return;
  }
  if(request!=3)return;
  if(result!=RESULT_OK||data==null){
   if(preferences.getBoolean("peer_access_pending",false))preferences.edit().putBoolean("peer_access_pending",false)
    .putBoolean("peer_install_pending",false).putString("peer_status","Folder selection cancelled. Try again when you’re ready.").apply();
   return;
  }
  final Uri tree=data.getData();
  if(tree==null||!"com.termux.documents".equals(tree.getAuthority())||!"/data/data/com.termux/files/home".equals(DocumentsContract.getTreeDocumentId(tree))){
   preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_pending",false).apply();
   message("Open the folder picker menu, select Termux, then tap Use this folder.");return;
  }
  final boolean peerAccess=preferences.getBoolean("peer_access_pending",false);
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
   if(peerAccess)ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).putBoolean("peer_access_ready",true).putBoolean("peer_access_recheck",false).putString("peer_status","Termux access enabled. Preparing standalone sync…").apply();
   else ReportService.prefs(this).edit().putBoolean("termux",true).putString("termux_status","Termux access enabled. Collecting processes…").apply();
   // Termux caches this property and accepts its reload broadcast only while visible.
   runOnUiThread(()->{
    Intent open=getPackageManager().getLaunchIntentForPackage("com.termux");
    if(open==null){
     preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_recheck",peerAccess).apply();
     message("Open Termux once, then return to Syncslop.");return;
    }
    startActivity(open);
    new Thread(()->{try{
     Thread.sleep(1500);
     Intent reload=new Intent("com.termux.app.reload_style");reload.setPackage("com.termux");
     reload.putExtra("com.termux.app.TermuxActivity.EXTRA_RECREATE_ACTIVITY",false);sendBroadcast(reload);
     Thread.sleep(500);if(peerAccess)PeerTermuxAccess.send(this,"prepare");else TermuxAccess.collect(this);
    }catch(Exception e){
     if(peerAccess)preferences.edit().putBoolean("peer_install_pending",false)
      .putString("peer_status","Open Termux, return to Syncslop, and try again.").apply();
     else preferences.edit().putString("termux_status",e.getMessage()).apply();
    }}).start();
   });
  }catch(Exception e){runOnUiThread(()->{
   if(peerAccess)preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_pending",false)
    .putString("peer_status","Could not read Termux settings. Choose the Termux home folder and try again.").apply();
   else message(e.getMessage());
  });}}).start();
 }

 @Override public void onBackPressed(){
  if(!"home".equals(screen))goBack();
  else super.onBackPressed();
 }

 @Override protected void onSaveInstanceState(Bundle state){
  state.putString("screen",screen);state.putString("before_settings",beforeSettings);
  state.putString("detail_key",detailKey);state.putString("detail_title",detailTitle);
  state.putString("detail_parent",detailParent);state.putBoolean("detail_existing",detailExisting);
  super.onSaveInstanceState(state);
 }

 @Override protected void onResume(){
  super.onResume();
  PeerTermuxResult.foreground=new java.lang.ref.WeakReference<>(this);
  preferences.registerOnSharedPreferenceChangeListener(peerChanges);
  nativeControls.received();
  handler.post(update);
  if(preferences.getBoolean("peer_enabled",false)){
   if(!preferences.getString("peer_update_request","").isEmpty()||(!requestedResumeCheck&&preferences.getBoolean("peer_auto_update",false))){
    requestedResumeCheck=true;
    peerAction(preferences.getString("peer_update_request","").isEmpty()?"bundle_status":"resume_update");
   }else if(PeerScreen.isStatusPage(screen))checkPeerStatus(false);
  }
 }

 @Override protected void onPause(){
  PeerTermuxResult.foreground.clear();
  preferences.unregisterOnSharedPreferenceChangeListener(peerChanges);
  handler.removeCallbacks(update);
  super.onPause();
 }
}
