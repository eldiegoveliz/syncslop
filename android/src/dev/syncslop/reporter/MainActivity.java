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
 private static final String TERMUX_SITE="https://github.com/termux/termux-app/releases/latest";
 private SharedPreferences preferences;
 AppAppearance appearance;
 private final java.util.Map<String, LinearLayout> settingsPages=new java.util.HashMap<>();
 private final java.util.Map<String, String> settingsTitles=new java.util.HashMap<>();
 String detailKey="", detailTitle="", detailParent="home";
 boolean detailExisting;
 private LinearLayout legacy;
 private CheckBox sendDiagnostics;
 private PeerScreen peerScreen;
 private NativePeerControls nativeControls;
 private String screen, beforeSettings;
 private long lastManualRefresh;
 private long lastVisibleCheck;
 // Cover the asynchronous picker write and Termux reload, even across rotation.
 private static long preparingUntil;
 private boolean preparingAccess(){
  return preferences.getBoolean("peer_install_pending",false)&&SystemClock.elapsedRealtime()<preparingUntil;
 }
 private String dispatchingAction="";
 private boolean requestedResumeCheck, startOnReturn;
 private final SharedPreferences.OnSharedPreferenceChangeListener peerChanges=(prefs,key)->{
  if("peer_native_receipt".equals(key))nativeControls.received();
  if(key!=null&&(key.startsWith("peer_")||key.startsWith("worker_install_"))&&peerScreen!=null)peerScreen.refresh();
 };
 private TextView peerFolder;
 private TextView status, reportingStatus, updateStatus, engineStatus;
 private TextView syncTitle,syncDetail,syncFacts,issueDetails,clipboardStatus;
 private Button issueToggle;
 private Switch shareClipboard;
 private boolean showIssues;
 private Switch automaticUpdates;
 private boolean refreshingUpdates;
 private String installedVersion="";
 private final Handler handler=new Handler();
 private final Runnable update=new Runnable(){public void run(){
  SharedPreferences preferences=ReportService.prefs(MainActivity.this);
  PeerTermuxAccess.expire(preferences);
  boolean enabled=UpdateChoice.BUILTIN.equals(preferences.getString("update_mode",UpdateChoice.MANUAL))&&preferences.getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls();
  if(automaticUpdates.isChecked()!=enabled){refreshingUpdates=true;try{automaticUpdates.setChecked(enabled);}finally{refreshingUpdates=false;}}
  String text=AppText.status(MainActivity.this,preferences.getString("peer_status","Standalone sync is not installed"));
  if(!text.contentEquals(status.getText()))status.setText(text);
  int engineVersion=NativePeerControls.json(preferences.getString("peer_overview","{}")).optInt("engine_version");
  String engine=engineVersion>0?getString(R.string.installed_engine_version,engineVersion)+"\n"+text:text;
  if(!engine.contentEquals(engineStatus.getText()))engineStatus.setText(engine);
  String reporting=DiagnosticConsent.allowed(preferences)?AppText.status(MainActivity.this,preferences.getString("status","Ready to connect"))+"\n"+AppText.status(MainActivity.this,preferences.getString("termux_status","")):getString(R.string.private_diagnostics_off);
  if(!reporting.contentEquals(reportingStatus.getText()))reportingStatus.setText(reporting);
  String update=AppText.status(MainActivity.this,preferences.getString("update_status",""));
  if(!update.contentEquals(updateStatus.getText()))updateStatus.setText(update);
  String clipboard=AppText.status(MainActivity.this,preferences.getString("clipboard_status","Clipboard sharing is off"));
  if(!clipboard.contentEquals(clipboardStatus.getText()))clipboardStatus.setText(clipboard);
  if(syncTitle.isShown())renderSyncStatus();
  if(peerScreen!=null)peerScreen.refresh();
  if(startOnReturn)resumeEngine();
  else nativeControls.poll();
  // Sync came back by itself, so there is nothing left to resume.
  if(recovery!=null&&canCheckPeerStatus()&&!preferences.getBoolean("peer_overview_failed",false)
    &&preferences.getLong("peer_overview_at",0)>recoveryShown)closeRecovery();
  long now=SystemClock.elapsedRealtime();
  long interval=preferences.getBoolean("peer_overview_failed",false)?60000:15000;
  if(!startOnReturn&&!preparingAccess()&&now-lastVisibleCheck>=interval&&PeerScreen.isStatusPage(screen)
    &&preferences.getBoolean("peer_enabled",false)&&!peerBusy()&&!nativeControls.pending()){
   lastVisibleCheck=now;
   checkPeerStatus(false);
  }
  handler.postDelayed(this,2000);
 }};
 @Override protected void attachBaseContext(Context base){
  AppLanguage.migrate(base);
  super.attachBaseContext(AppLanguage.localized(base));
 }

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
  startOnReturn=state!=null&&state.getBoolean("start_on_return",false);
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
   getIntent().removeExtra(Intent.EXTRA_TEXT);
   if(shared!=null){
    String text=shared.toString();
    if(PairingCode.looksLike(text)){
     showPeerScreen("devices");handler.post(()->nativeControls.reviewShared(text));
    }else if(PairingCode.browserTicket(text))message(getString(R.string.pairflow_browser_private));
    else ClipboardSync.send(this,text);
   }
  }
 }

 private void buildSettings(){
  LinearLayout layout=settingsCategory("settings",getString(R.string.settings));
  int padding=Math.round(16*getResources().getDisplayMetrics().density);
  try{installedVersion=getPackageManager().getPackageInfo(getPackageName(),0).versionName;}catch(PackageManager.NameNotFoundException ignored){}
  // Sync, Appearance, General, Support, Advanced. Every earlier page and action stays reachable.
  settingsHeading(layout,getString(R.string.synchronization));
  LinearLayout sync=settingsLink(layout,"sync",R.string.sync_engine);
  button(sync,R.string.start_sync,()->peerAction("start"));
  button(sync,R.string.stop_sync,()->peerAction("stop"));
  button(sync,R.string.check_device_status,()->checkPeerStatus(true));
  addFeatureSettings(layout);
  LinearLayout connection=settingsLink(layout,"connection",R.string.private_server);
  button(layout,R.string.notifications,()->startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
    .putExtra(Settings.EXTRA_APP_PACKAGE,getPackageName())));
  settingsHeading(layout,getString(R.string.appearance));
  layout.addView(new AppearanceControls(this));
  readingOption(layout,getString(R.string.higher_text_contrast),AppAppearance.CONTRAST_KEY,appearance.highContrast);
  readingOption(layout,getString(R.string.larger_small_text),AppAppearance.LARGE_TEXT_KEY,appearance.largeText);
  settingsHeading(layout,getString(R.string.general));
  layout.addView(PeerScreen.actionRow(this, R.string.language, getString(AppLanguage.selected(this).label), this::chooseLanguage));
  LinearLayout updates=settingsLink(layout,"updates",R.string.updates);
  settingsHeading(layout,getString(R.string.support));
  button(layout,R.string.sync_diagnostics,()->showPeerScreen("settings.activity"));
  button(layout,R.string.repair_termux,this::repairTermux);
  LinearLayout about=settingsLink(layout,"about",R.string.about);
  settingsHeading(layout,getString(R.string.advanced));
  LinearLayout advanced=settingsLink(layout,"diagnostics",R.string.engine_and_recovery);
  settingsHeading(advanced,getString(R.string.engine_access));
  button(advanced,R.string.choose_setup_data,()->{Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);startActivityForResult(picker,13);});
  peerFolder=new TextView(this);showPeerFolder();advanced.addView(peerFolder);
  peerMetadata=new EditText(this);peerMetadata.setSingleLine(true);peerMetadata.setHint(getString(R.string.signed_update_channel));peerMetadata.setText(ReportService.prefs(this).getString("peer_metadata_url",""));advanced.addView(peerMetadata);
  button(advanced,R.string.check_signed_update,()->peerAction("check_update"));
  button(advanced,R.string.install_signed_update,()->new AlertDialog.Builder(this).setMessage(getString(R.string.confirm_signed_update)).setPositiveButton(getString(R.string.update),(d,w)->peerAction("update")).setNegativeButton(getString(R.string.cancel),null).show());
  button(advanced,R.string.restore_previous_release,()->new AlertDialog.Builder(this).setMessage(getString(R.string.confirm_restore_release)).setPositiveButton(getString(R.string.restore),(d,w)->peerAction("rollback")).setNegativeButton(getString(R.string.cancel),null).show());
  legacy=connection;
  TextView intro=new TextView(this);intro.setText(getString(R.string.connect_phone_intro));intro.setTextSize(17);intro.setPadding(0,NativeUi.dp(intro,12),0,NativeUi.dp(intro,20));legacy.addView(intro);
  server=new EditText(this);server.setSingleLine(true);server.setHint(getString(R.string.dashboard_address));server.setText(ReportService.prefs(this).getString("server",""));legacy.addView(server);
  code=new EditText(this);code.setSingleLine(true);code.setHint(getString(R.string.dashboard_setup_code));legacy.addView(code);
  if(getIntent().getData()!=null&&"syncslop".equals(getIntent().getData().getScheme())){
   String s=getIntent().getData().getQueryParameter("server"),c=getIntent().getData().getQueryParameter("code");if(s!=null)server.setText(s);if(c!=null)code.setText(c);
  }
  button(legacy,R.string.connect_phone,()->connect());
  sendDiagnostics=new CheckBox(this);
  sendDiagnostics.setText(R.string.private_diagnostics_consent);
  sendDiagnostics.setChecked(DiagnosticConsent.allowed(preferences));
  legacy.addView(sendDiagnostics);
  sendDiagnostics.setOnCheckedChangeListener((view,checked)->{
   if(checked&&!preferences.contains("token")){view.setChecked(false);message(getString(R.string.connect_phone_first));return;}
   SharedPreferences.Editor change=preferences.edit();
   if(checked)change.putString("diagnostic_server",preferences.getString("server",""));
   else change.remove("diagnostic_server").remove("termux_report").remove("management_report").remove("termux_at").remove("management_at").remove("status");
   change.apply();
   if(checked)startReporting();
  });
  button(legacy,R.string.start_reporting,()->startReporting());
  button(legacy,R.string.stop_reporting,()->{ReportService.prefs(this).edit().putBoolean("enabled",false).putString("status","Reporting stopped").apply();stopService(new Intent(this,ReportService.class));});
  button(legacy,R.string.deletion_review,this::reviewServerChanges);
  button(legacy,R.string.open_dashboard,this::openDashboard);
  TextView termux=new TextView(this);termux.setText(getString(R.string.include_existing_worker));termux.setTextSize(17);termux.setPadding(0,NativeUi.dp(termux,24),0,NativeUi.dp(termux,8));legacy.addView(termux);
  TextView explanation=new TextView(this);explanation.setText(getString(R.string.select_termux_home));legacy.addView(explanation);
  button(legacy,R.string.enable_termux_reporting,()->{
   ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).apply();
   try{getPackageManager().getPackageInfo("com.termux",0);
    if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},2);
    else chooseHome();
   }catch(Exception e){message(getString(R.string.termux_not_visible));}
  });
  reportingStatus=new TextView(this);legacy.addView(reportingStatus);
  LinearLayout live=settingsCategory("settings.activity",getString(R.string.sync_diagnostics));
  addLiveSyncDetails(live);
  settingsHeading(updates,getString(R.string.application));
  updates.addView(PeerScreen.actionRow(this,R.string.app_version,installedVersion,()->showPeerScreen("settings.about")));
  settingsHeading(updates,getString(R.string.update_provider));
  Spinner modes=new Spinner(this);
  modes.setAdapter(new ArrayAdapter<String>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{getString(R.string.manual), getString(R.string.external_updates), getString(R.string.builtin_updater)}));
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
  button(updates,R.string.open_releases,()->startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse("https://github.com/eldiegoveliz/syncslop/releases"))));
  automaticUpdates=new Switch(this);automaticUpdates.setText(getString(R.string.check_automatically));automaticUpdates.setChecked(UpdateChoice.BUILTIN.equals(mode)&&ReportService.prefs(this).getBoolean("auto_updates",false));updates.addView(automaticUpdates);
  automaticUpdates.setOnCheckedChangeListener((button,checked)->{
   if(refreshingUpdates)return;
   if(checked&&!UpdateChoice.BUILTIN.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){automaticUpdates.setChecked(false);message(getString(R.string.select_builtin_first));return;}
   if(checked&&!getPackageManager().canRequestPackageInstalls()){
    automaticUpdates.setChecked(false);
    new AlertDialog.Builder(this).setMessage(getString(R.string.allow_app_installs))
     .setPositiveButton(getString(R.string.open_android_settings),(dialog,which)->startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),8))
     .setNegativeButton(getString(R.string.cancel),null).show();
   }else{if(!checked)Updater.cancel(this);ReportService.prefs(this).edit().putBoolean("auto_updates",checked).putString("update_status",checked?"Dashboard update checks enabled":"Automatic app checks disabled").apply();if(checked)Updater.check(this,false);}
  });
  button(updates,R.string.check_app_updates,()->{
   if(UpdateChoice.EXTERNAL.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){message(getString(R.string.obtainium_manages_updates));return;}
   if(!getPackageManager().canRequestPackageInstalls()){startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),9);return;}
   Updater.check(this,true);
  });
  updateStatus=new TextView(this);updates.addView(updateStatus);
  settingsHeading(updates,getString(R.string.sync_engine));
  engineStatus=new TextView(this);updates.addView(engineStatus);
  button(updates,R.string.check_bundled_engine,()->peerAction("bundle_status"));
  button(updates,R.string.install_bundled_engine,()->new AlertDialog.Builder(this).setMessage(getString(R.string.confirm_bundled_engine))
   .setPositiveButton(getString(R.string.update),(d,w)->{String pending=ReportService.prefs(this).getString("peer_update_request","");peerAction(pending.isEmpty()?"bundle_update":"resume_update");}).setNegativeButton(getString(R.string.cancel),null).show());
  Switch engineUpdates=new Switch(this);engineUpdates.setText(getString(R.string.keep_engine_matched));engineUpdates.setChecked(ReportService.prefs(this).getBoolean("peer_auto_update",false));updates.addView(engineUpdates);
  engineUpdates.setOnCheckedChangeListener((button,checked)->{ReportService.prefs(this).edit().putBoolean("peer_auto_update",checked).apply();if(checked)peerAction("bundle_status");});
  button(about,R.string.license_and_notices,()->{try{message(new String(PeerTermuxAccess.asset(this,"NOTICE"),"UTF-8")+"\n\n"+new String(PeerTermuxAccess.asset(this,"LICENSE"),"UTF-8"));}catch(Exception error){message(getString(R.string.license_summary));}});
  status=new TextView(this);status.setTextSize(appearance.smallSize());status.setPadding(0,NativeUi.dp(status,24),0,0);advanced.addView(status);
  TextView version=new TextView(this);version.setText(getString(R.string.version_number,installedVersion));version.setTextSize(appearance.smallSize());version.setTextColor(appearance.muted);
  version.setPadding(0,padding,0,0);about.addView(version);
  server.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_VARIATION_URI);
  server.setContentDescription(getString(R.string.dashboard_address));
  code.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
  code.setContentDescription(getString(R.string.dashboard_setup_code));
  peerMetadata.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_VARIATION_URI);
  peerMetadata.setContentDescription(getString(R.string.signed_update_channel_description));
  for(LinearLayout page:settingsPages.values())NativeUi.settings(this,page);
 }
 private void readingOption(LinearLayout page,String label,String key,boolean checked){
  Switch box=new Switch(this);
  box.setText(label);
  box.setChecked(checked);
  box.setTextSize(17);
  box.setTextColor(appearance.ink);
  box.setMinimumHeight(NativeUi.dp(box,48));
  box.setOnCheckedChangeListener((button,value)->{
   savePeerOptions();
   preferences.edit().putBoolean(key,value).apply();
   recreate();
  });
  page.addView(box);
 }

 private void chooseLanguage(){
  AppLanguage.Choice[] choices=AppLanguage.Choice.values();
  CharSequence[] labels=new CharSequence[choices.length];
  for(int i=0;i<choices.length;i++)labels[i]=getString(choices[i].label);
  new AlertDialog.Builder(this).setTitle(R.string.language)
   .setSingleChoiceItems(labels,AppLanguage.selected(this).ordinal(),(dialog,which)->{
    dialog.dismiss();
    savePeerOptions();
    AppLanguage.select(this,choices[which]);
   }).setNegativeButton(R.string.cancel,null).show();
 }

 void applyAppearance(String key,String value){
  savePeerOptions();
  preferences.edit().putString(key,value).apply();
  recreate();
 }

 private void addLiveSyncDetails(LinearLayout layout){
  syncTitle=new TextView(this);syncTitle.setTextSize(20);layout.addView(syncTitle);
  syncDetail=new TextView(this);syncDetail.setTextColor(appearance.ink);layout.addView(syncDetail);
  syncFacts=new TextView(this);syncFacts.setTextColor(appearance.muted);layout.addView(syncFacts);
  issueToggle=PeerScreen.actionRow(this,R.string.show_file_operations,"",()->{
   showIssues=!showIssues;renderSyncIssues(ReportService.currentSyncStatus(this));
  });
  layout.addView(issueToggle);
  issueDetails=new TextView(this);issueDetails.setTextIsSelectable(true);layout.addView(issueDetails);
 }
 private void renderSyncStatus(){
  SyncStatus value=ReportService.currentSyncStatus(this);
  syncTitle.setTextColor("attention".equals(value.state)||"retrying".equals(value.state)?appearance.attention:appearance.ink);
  syncTitle.setText(displayText(AppText.status(this,value.title.isEmpty()?SyncStatus.label(value.state):value.title),160));
  syncDetail.setText(displayText(AppText.status(this,value.detail),1200));
  StringBuilder facts=new StringBuilder();
  if(value.hasSample){
   if(value.relay!=null){
    SyncStatus.Relay relay=value.relay;
    facts.append(getString(R.string.sync_mode_detail,getString("active".equals(relay.mode)?R.string.active:R.string.lazy)));
    facts.append("\n").append(getString(R.string.phone_queue_detail,
     getResources().getQuantityString(R.plurals.file_count,relay.waiting,relay.waiting),
     android.text.format.Formatter.formatFileSize(this,relay.queuedBytes)));
    facts.append("\n").append(getString(R.string.vps_verified_detail,
     getResources().getQuantityString(R.plurals.file_count,relay.saved,relay.saved),
     android.text.format.Formatter.formatFileSize(this,relay.savedBytes),
     android.text.format.Formatter.formatFileSize(this,relay.capacity)));
    if("ready".equals(relay.state))facts.append("\n").append(getString(R.string.vps_ready));
    if("waiting_space".equals(relay.state))facts.append("\n").append(getString(R.string.vps_waiting));
    if("paused".equals(relay.state))facts.append("\n").append(getString(R.string.relay_paused));
    if(relay.oversized>0)facts.append("\n").append(getResources().getQuantityString(R.plurals.oversized_vps,relay.oversized,relay.oversized));
    if(relay.saved>0&&!value.laptopOnline)facts.append("\n").append(getString(R.string.relay_retained));
    facts.append("\n\n");
   }
   facts.append(value.checks(this));
   facts.append("\n").append(getString(R.string.phone_laptop_status,
    getString(value.phoneOnline?R.string.online_status:R.string.offline_status),
    getString(value.laptopOnline?R.string.online_status:R.string.offline_status)));
   if(value.lastSuccessAt!=null)facts.append("\n").append(getString(R.string.last_sync_detail,java.text.DateFormat.getDateTimeInstance(java.text.DateFormat.SHORT,java.text.DateFormat.SHORT,AppLanguage.locale(this)).format(new java.util.Date(value.lastSuccessAt*1000))));
   for(SyncStatus.Collection collection:value.collections){
    facts.append("\n\n").append(displayText(collection.name,120)).append(" · ").append(AppText.status(this,SyncStatus.label(collection.state)));
    facts.append("\n").append(getString(R.string.sync_checks_detail,collection.pendingChecks,collection.retryingPaths));
    if(collection.lastError!=null&&!collection.lastError.equals(value.detail))
     facts.append("\n").append(displayText(AppText.status(this,collection.lastError),300));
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
   issueToggle.setText(getString(R.string.show_file_operations));
   return;
  }
  issueToggle.setText(getString(R.string.hide_file_operations));
  StringBuilder detail=new StringBuilder();
  for(SyncIssue issue:status.issues){
   if(detail.length()>0)detail.append("\n\n");
   detail.append(issue.direction(this)).append("\n").append(issue.collection).append(" / ").append(issue.path)
    .append("\n").append(issue.reason(this));
   if(!issue.related.isEmpty())detail.append("\n").append(getString(R.string.remaining_file_detail,issue.related));
   if(issue.bytes>0)detail.append("\n").append(android.text.format.Formatter.formatFileSize(this,issue.bytes));
   if(issue.attempts>1)detail.append(" · ").append(getString(R.string.attempts_detail,issue.attempts));
   detail.append("\n").append(issue.nextStep(this));
  }
  if(status.moreIssues){
   if(detail.length()>0)detail.append("\n\n");
   detail.append(getString(R.string.more_paths));
  }
  String text=detail.toString();
  if(!text.contentEquals(issueDetails.getText()))issueDetails.setText(text);
 }
 static String displayText(String text,int limit){
  String safe=text.replaceAll("[\\p{Cntrl}&&[^\\n\\t]]"," ");
  return safe.length()>limit?safe.substring(0,limit)+"…":safe;
 }
 void enableClipboardSharing(){
  shareClipboard.setChecked(true);
  if(ClipboardSync.enabled(this))message(getString(R.string.clipboard_sharing_enabled));
 }
 private void showPeerFolder(){String path=ReportService.prefs(this).getString("peer_data_root","");peerFolder.setText(path.isEmpty()?getString(R.string.default_data_folder):getString(R.string.data_folder_detail,new java.io.File(path).getName()));}
 LinearLayout settingsCategory(String route,String title){
  LinearLayout page=PeerScreen.column(this);
  settingsPages.put(route,page);
  settingsTitles.put(route,title);
  return page;
 }
 LinearLayout settingsLink(LinearLayout parent,String id,int title){
  String route="settings."+id;
  button(parent,title,()->showPeerScreen(route));
  return settingsCategory(route,getString(title));
 }
 void settingsHeading(LinearLayout parent,String label){
  TextView heading=NativeUi.sectionLabel(this,label);
  heading.setTag(NativeUi.SECTION);
  heading.setPadding(0,NativeUi.dp(heading,parent.getChildCount()==0?16:40),0,NativeUi.dp(heading,4));
  parent.addView(heading);
 }

 private void addFeatureSettings(LinearLayout layout){
  LinearLayout clipboard=settingsLink(layout,"clipboard",R.string.shared_clipboard);
  shareClipboard=new Switch(this);
  shareClipboard.setText(getString(R.string.share_clipboard_laptop));
  shareClipboard.setChecked(ClipboardSync.enabled(this));clipboard.addView(shareClipboard);
  shareClipboard.setOnCheckedChangeListener((button,checked)->{
   if(checked&&!preferences.contains("token")){shareClipboard.setChecked(false);message(getString(R.string.connect_server_first));return;}
   preferences.edit().putBoolean("clipboard_enabled",checked).apply();
   ClipboardSync.executor.execute(()->ClipboardSync.tick(getApplicationContext()));
  });
  clipboardStatus=new TextView(this);clipboard.addView(clipboardStatus);
  Switch preview=new Switch(this);
  preview.setText(getString(R.string.clipboard_preview_before_send));
  preview.setChecked(QuickClipboard.previews(this));
  preview.setOnCheckedChangeListener((button,checked)->preferences.edit().putBoolean(QuickClipboard.PREVIEW_KEY,checked).apply());
  clipboard.addView(preview);
  TextView previewDetail=new TextView(this);previewDetail.setText(getString(R.string.clipboard_preview_detail));clipboard.addView(previewDetail);
 }
 LinearLayout settingsPage(String route){return settingsPages.getOrDefault(route,settingsPages.get("settings"));}
 String pageTitle(String route){
  if("folder.detail".equals(route)||"device.detail".equals(route))return detailTitle;
  return settingsTitles.getOrDefault(route,getString(PeerScreen.screenTitle(route)));
 }
 void openDetail(boolean folder,String key,String title,boolean existing){
  detailKey=key;detailTitle=title;detailExisting=existing;detailParent=screen;
  showPeerScreen(folder?"folder.detail":"device.detail");
 }
 private String parentPage(){
  if("folder.detail".equals(screen)||"device.detail".equals(screen))return detailParent;
  if(screen.startsWith("settings."))return "settings";
  if("settings".equals(screen))return beforeSettings;
  return "home";
 }
 String backLabel(){return pageTitle(parentPage());}
 void goBack(){showPeerScreen(parentPage());}
 void showUpdates(){showPeerScreen("settings.updates");}
 void refreshExistingStatus(){
  if(preferences.getBoolean("enabled",false)){
   try{startService(new Intent(this,ReportService.class).setAction("dev.syncslop.reporter.REFRESH_STATUS"));}
   catch(IllegalStateException ignored){} // Android can refuse while the app is leaving the screen.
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
 /** A failed check can take seconds to answer, so the retry stays visible until it does, within the check limit. */
 boolean manuallyRefreshing(){
  if(lastManualRefresh==0)return false;
  long age=SystemClock.elapsedRealtime()-lastManualRefresh;
  return age<2000||age<SyncStatus.CHECK_LIMIT_MS&&preferences.getBoolean("enabled",false)&&!preferences.getString("token","").isEmpty()
    &&ReportService.lastAttempt()<lastManualRefresh;
 }
 void openTailscale(){
  Intent open=ServerReach.tailscale(this);
  if(open==null){message(getString(R.string.reach_vpn_off));return;}
  try{startActivity(open);}catch(ActivityNotFoundException error){message(getString(R.string.reach_vpn_off));}
 }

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

 /** Retry the bundled worker install, asking for Termux access first when it is missing. */
 void retryWorkerInstall(){
  runWorker(false);
 }

 /** Start the worker from its row, also after a pause. */
 void startWorker(){
  runWorker(true);
 }

 private void runWorker(boolean start){
  String blocked=WorkerTermuxInstall.blocker(this);
  if(blocked.equals("permission")){requestPermissions(new String[]{TERMUX_PERMISSION},21);return;}
  if(!blocked.isEmpty()){message(getString(blocked.equals("termux_old")?R.string.worker_termux_old:R.string.worker_termux_missing));return;}
  if(start)WorkerTermuxInstall.start(this);else WorkerTermuxInstall.maybe(this,true);
 }

 boolean hasTermux(){
  try{return PeerTermuxAccess.supported(getPackageManager().getPackageInfo("com.termux",0).versionName);}
  catch(PackageManager.NameNotFoundException error){return false;}
 }

 void beginSetup(){
  if(preferences.getBoolean("peer_enabled",false)){
   showPeerScreen("devices");
   checkPeerStatus(false);
   // Once, now that there is a sync to report on: a start that fails after a restart is shown as a notification.
   if(Build.VERSION.SDK_INT>=33&&!preferences.getBoolean("sync_notice_asked",false)
     &&checkSelfPermission("android.permission.POST_NOTIFICATIONS")!=PackageManager.PERMISSION_GRANTED){
    preferences.edit().putBoolean("sync_notice_asked",true).apply();
    requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},13);
   }
   return;
  }
  if(!hasTermux()){
   try{startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(TERMUX_SITE)));}
   catch(ActivityNotFoundException error){message(getString(R.string.get_termux_in_browser));}
   return;
  }
  installPeer();
 }

 private void resumeEngine(){
  if(peerBusy())return;
  if(!preferences.getBoolean("peer_enabled",false)||!canCheckPeerStatus()){
   startOnReturn=false;
   return;
  }
  if(!preferences.getString("peer_update_request","").isEmpty()){
   if(requestedRecoveryUpdate){
    startOnReturn=false;
    message(AppText.status(this,preferences.getString("peer_status","")));
    return;
   }
   requestedRecoveryUpdate=true;
   peerAction("resume_update");
   return;
  }
  lastVisibleCheck=SystemClock.elapsedRealtime()-15000;
  peerAction("start");
  startOnReturn=false;
 }
 private boolean requestedRecoveryUpdate;
 private AlertDialog recovery;
 private long recoveryShown;
 private void showRecovery(AlertDialog.Builder dialog){recoveryShown=System.currentTimeMillis();recovery=dialog.show();}
 private void closeRecovery(){if(recovery!=null)recovery.dismiss();recovery=null;}
 void recoverEngine(){
  // A quick second tap arrives before the dialog covers the button.
  if(recovery!=null&&recovery.isShowing())return;
  PeerTermuxAccess.cancelStatus(preferences);
  if(peerBusy()){message(getString(R.string.syncslop_finishing_check));return;}
  if(!hasTermux()){message(getString(R.string.install_termux_and_return));return;}
  if(!canCheckPeerStatus()){
   showRecovery(new AlertDialog.Builder(this).setMessage(R.string.allow_termux_commands)
    .setPositiveButton(R.string.open_app_settings,(dialog,which)->startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,Uri.parse("package:"+getPackageName()))))
    .setNegativeButton(R.string.cancel,null));
   return;
  }
  showRecovery(new AlertDialog.Builder(this).setMessage(R.string.resume_termux)
   .setPositiveButton(R.string.setupguide_open_termux,(dialog,which)->{
    Intent open=getPackageManager().getLaunchIntentForPackage("com.termux");
    if(open==null){message(getString(R.string.open_termux_retry));return;}
    try{requestedRecoveryUpdate=false;startActivity(open);handler.removeCallbacks(update);startOnReturn=true;}
    catch(ActivityNotFoundException error){startOnReturn=false;message(getString(R.string.open_termux_retry));}
   }).setNegativeButton(R.string.cancel,null));
 }

 void repairTermux(){
  PeerTermuxAccess.cancelStatus(preferences);
  if(peerBusy()){message(getString(R.string.syncslop_finishing_check));return;}
  preferences.edit().putBoolean("peer_access_recheck",true).apply();installPeer();
 }

 private void installPeer(){
  if(peerBusy())return;
  savePeerOptions();
  if(!hasTermux()){message(getString(R.string.install_termux_and_return));return;}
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
  return !dispatchingAction.isEmpty()||PeerTermuxAccess.busy(preferences);
 }

 String activePeerAction(){
  if(!dispatchingAction.isEmpty())return dispatchingAction;
  return peerBusy()?preferences.getString("peer_active_action",""):"";
 }

 boolean canCheckPeerStatus(){return hasTermux()&&checkSelfPermission(TERMUX_PERMISSION)==PackageManager.PERMISSION_GRANTED;}

 NativePeerControls nativeControls(){return nativeControls;}

 private final ExistingSyncView existingSyncView=new ExistingSyncView(this);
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
   if(manual)message(getString(R.string.check_requires_termux));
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
     if("start".equals(action))preferences.edit().putBoolean("peer_overview_failed",true).putString("peer_start_error",getString(R.string.open_termux_retry)).apply();
     failure="Could not complete this step. Open Termux once, return to Syncslop, then try again.";
     preferences.edit().putString("peer_status",failure).putBoolean("peer_install_pending",false).apply();
    }
   }
   final String messageText=failure;
   runOnUiThread(()->{
    dispatchingAction="";
    if(peerScreen!=null)peerScreen.refresh();
    if(messageText!=null&&PeerScreen.isSettings(screen))message(AppText.status(this,messageText));
   });
  },"syncslop-device-control").start();
 }

 private NativeDeletionReview deletionReview;
 private NativeConflictReview conflictReview;
 void reviewConflicts(String collection,String title){
  if(conflictReview!=null)conflictReview.close();
  conflictReview=new NativeConflictReview(this,ReportService.prefs(this),collection,title);
  conflictReview.show();
 }
 NativeConflictReview conflictReview(){return conflictReview;}
 void reviewServerChanges(){
  if(deletionReview!=null)deletionReview.close();
  deletionReview=new NativeDeletionReview(this,ReportService.prefs(this));
  deletionReview.show();
 }
 @Override protected void onDestroy(){
  if(deletionReview!=null)deletionReview.close();
  if(conflictReview!=null)conflictReview.close();
  closeRecovery();
  super.onDestroy();
 }
 private void showControls(String url,boolean peer){
  if(isFinishing()||isDestroyed())return;
  startActivity(new Intent(this,EmbeddedPageActivity.class).putExtra("url",url).putExtra("peer",peer));
 }
 void reviewPeerChanges(){
  if(peerBusy()){message(getString(R.string.review_busy));return;}
  peerAction("open");
 }
 void openPeerPage(String url){
  if(PeerTermuxResult.foreground.get()!=this)return;
  showControls(url+"&view=recovery",true);
 }
 void openDashboard(){
  final String address=ReportService.prefs(this).contains("token")?ReportService.prefs(this).getString("server",""):server.getText().toString();
  new Thread(()->{try{
   String destination=Net.server(address);
   if(ReportService.prefs(this).contains("token")){
    JSONObject ticket=Net.post(destination,"/api/web-ticket",new JSONObject(),ReportService.prefs(this).getString("token",null));
    destination+="/#login="+ticket.getString("ticket");
   }
   final String url=destination;
   runOnUiThread(()->showControls(url,false));
  }catch(Exception e){runOnUiThread(()->message(AppText.status(this,e.getMessage())));}}).start();
 }
 private void button(LinearLayout layout,int label,Runnable action){layout.addView(PeerScreen.actionRow(this,label,"",action));}
 private void message(String text){new AlertDialog.Builder(this).setMessage(text).setPositiveButton(R.string.ok,null).show();}
 private void connect(){
  final String enteredServer=server.getText().toString(),enteredCode=code.getText().toString().trim();
  new Thread(()->{try{
   String address=Net.server(enteredServer);JSONObject request=new JSONObject();request.put("code",enteredCode);
   JSONObject result=Net.post(address,"/api/enroll",request,null);
   if(!"phone".equals(result.getString("device")))throw new IOException(getString(R.string.phone_setup_code_required));
   ReportService.prefs(this).edit().remove("diagnostic_server").remove("termux_report").remove("management_report").putString("server",address).putString("token",result.getString("token")).putString("status","Phone connected").commit();
   runOnUiThread(()->{code.setText("");sendDiagnostics.setChecked(false);startReporting();});
  }catch(Exception e){runOnUiThread(()->message(AppText.status(this,e.getMessage())));}}).start();
 }
 void startReporting(){
  if(!ReportService.prefs(this).contains("token")){message(getString(R.string.connect_phone_first));return;}
  if(Build.VERSION.SDK_INT>=33&&checkSelfPermission("android.permission.POST_NOTIFICATIONS")!=PackageManager.PERMISSION_GRANTED){requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},1);return;}
  ReportService.prefs(this).edit().putBoolean("enabled",true).apply();
  try{startForegroundService(new Intent(this,ReportService.class));}catch(Exception e){message(AppText.status(this,e.getMessage()));}
 }
 @Override public void onRequestPermissionsResult(int request,String[] permissions,int[] granted){
  super.onRequestPermissionsResult(request,permissions,granted);
  if(request==1&&granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)startReporting();
  if(request==12){if(granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)continuePeerInstall();else {
   preferences.edit().putBoolean("peer_install_pending",false).putString("peer_status","Permission is needed to set up this phone. If Android no longer asks, open Syncslop’s permissions in Android settings.").apply();
   if(!shouldShowRequestPermissionRationale(TERMUX_PERMISSION)){
    new AlertDialog.Builder(this).setMessage(getString(R.string.allow_termux_commands))
     .setPositiveButton(getString(R.string.open_app_settings),(dialog,which)->startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,Uri.parse("package:"+getPackageName()))))
     .setNegativeButton(getString(R.string.later),null).show();
   }
  }}
  if(request==2&&granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)chooseHome();
  if(request==21){
   if(granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)WorkerTermuxInstall.maybe(this,true);
   else if(!shouldShowRequestPermissionRationale(TERMUX_PERMISSION))
    new AlertDialog.Builder(this).setMessage(getString(R.string.allow_termux_commands))
     .setPositiveButton(getString(R.string.open_app_settings),(dialog,which)->startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,Uri.parse("package:"+getPackageName()))))
     .setNegativeButton(getString(R.string.later),null).show();
  }
 }
 private void chooseHome(){
  Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
  picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
  picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI,DocumentsContract.buildDocumentUri("com.termux.documents","/data/data/com.termux/files/home"));
  try{startActivityForResult(picker,3);}
  catch(ActivityNotFoundException error){
   preferences.edit().putBoolean("peer_access_pending",false).putBoolean("peer_install_pending",false).apply();
   message(getString(R.string.setupguide_picker_help));
  }
 }
 private Uri child(Uri tree,Uri parent,String wanted) throws Exception{
  Uri children=DocumentsContract.buildChildDocumentsUriUsingTree(tree,DocumentsContract.getDocumentId(parent));
  try(Cursor cursor=getContentResolver().query(children,new String[]{DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_DISPLAY_NAME},null,null,null)){
   while(cursor!=null&&cursor.moveToNext())if(wanted.equals(cursor.getString(1)))return DocumentsContract.buildDocumentUriUsingTree(tree,cursor.getString(0));
  }return null;
 }
 @Override protected void onActivityResult(int request,int result,Intent data){
  super.onActivityResult(request,result,data);
  if(request==9){if(getPackageManager().canRequestPackageInstalls())Updater.check(this,true);return;}
  if(request==8){if(getPackageManager().canRequestPackageInstalls())automaticUpdates.setChecked(true);else message(getString(R.string.updates_remain_off));return;}
  if((request==13||request==NativePeerControls.CHOOSE_FOLDER)&&result==RESULT_OK&&data!=null){
   Uri selected=data.getData();if(selected==null)return;
   String path="",id=DocumentsContract.getTreeDocumentId(selected);
   if("com.termux.documents".equals(selected.getAuthority())&&id.startsWith("/"))path=id;
   else if("com.android.externalstorage.documents".equals(selected.getAuthority())){
    String[] parts=id.split(":",2);
    if(parts.length==2&&parts[0].equals("primary"))path="/storage/emulated/0/"+parts[1];
    else if(parts.length==2&&parts[0].matches("[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}"))path="/storage/"+parts[0]+"/"+parts[1];
   }
   if(path.isEmpty()||java.util.Arrays.asList(path.split("/")).contains("..")){message(getString(R.string.choose_storage_folder));return;}
   if(request==NativePeerControls.CHOOSE_FOLDER){nativeControls.folderChosen(path);return;}
   ReportService.prefs(this).edit().putString("peer_data_root",path).apply();showPeerFolder();message(getString(R.string.selected_data_folder));return;
  }
  if(request!=3)return;
  if(result!=RESULT_OK||data==null){
   if(preferences.getBoolean("peer_access_pending",false))preferences.edit().putBoolean("peer_access_pending",false)
    .putBoolean("peer_install_pending",false).putString("peer_status",getString(R.string.folder_selection_cancelled)).apply();
   return;
  }
  final Uri tree=data.getData();
  if(tree==null||!"com.termux.documents".equals(tree.getAuthority())||!"/data/data/com.termux/files/home".equals(DocumentsContract.getTreeDocumentId(tree))){
   preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_pending",false).apply();
   message(getString(R.string.pick_termux_home));return;
  }
  final boolean peerAccess=preferences.getBoolean("peer_access_pending",false);
  if(peerAccess)preparingUntil=SystemClock.elapsedRealtime()+30000;
  new Thread(()->{try{
   Uri home=DocumentsContract.buildDocumentUriUsingTree(tree,DocumentsContract.getTreeDocumentId(tree));
   Uri dot=child(tree,home,".termux");if(dot==null)dot=DocumentsContract.createDocument(getContentResolver(),home,DocumentsContract.Document.MIME_TYPE_DIR,".termux");
   Uri properties=child(tree,dot,"termux.properties");String existing="";
   if(properties!=null){try(InputStream input=getContentResolver().openInputStream(properties)){ByteArrayOutputStream bytes=new ByteArrayOutputStream();byte[] buffer=new byte[4096];int n;while((n=input.read(buffer))!=-1){bytes.write(buffer,0,n);if(bytes.size()>65536)throw new IOException(getString(R.string.termux_settings_too_large));}existing=bytes.toString("UTF-8");}}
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
     message(getString(R.string.open_termux_return));return;
    }
    if(peerAccess)Toast.makeText(this,R.string.terminal_return,Toast.LENGTH_LONG).show();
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
   else message(AppText.status(this,e.getMessage()));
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
  state.putBoolean("start_on_return",startOnReturn);
  super.onSaveInstanceState(state);
 }

 @Override protected void onResume(){
  super.onResume();
  PeerTermuxAccess.checkBoot(this);
  PeerTermuxResult.foreground=new java.lang.ref.WeakReference<>(this);
  SyncNotice.clear(this);
  preferences.registerOnSharedPreferenceChangeListener(peerChanges);
  nativeControls.received();
  handler.post(update);
  // Also starts the status service again if Android ended it, and checks at once after leaving a VPN app.
  if(existingSync()!=null)refreshExistingStatus();
  // The signed worker in this APK installs itself without the server, and starts again if it stopped.
  WorkerTermuxInstall.opened(this);
  if(startOnReturn){
   PeerTermuxAccess.cancelStatus(preferences);
   resumeEngine();
   return;
  }
  if(!preparingAccess()&&preferences.getBoolean("peer_enabled",false)){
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
