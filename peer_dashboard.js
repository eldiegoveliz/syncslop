'use strict';
const $ = (selector, root=document) => root.querySelector(selector);
let latest=null, networkArgs=null, trashOffset=0, authenticated=false;
const archivePageSize=25;
let archiveOffset=0, archiveOutboxOffset=0, archiveBrowserTotal=0, archiveOutboxTotal=0;
let archiveRequest=0, archiveOutboxRequest=0, archivesLoaded=false, archiveOutboxLoaded=false;
let archiveDiscoveryOffset=0, archiveDiscoveryRequest=0, archiveDiscoveryLoaded=false;
function node(tag,text,className){const value=document.createElement(tag);if(text!==undefined)value.textContent=text;if(className)value.className=className;return value;}
// Inline icons keep the installed dashboard self-contained, including offline web views.
function icon(name){
  const paths={folder:'M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z',chevron:'m9 5 7 7-7 7',device:'M3 4h18v13H3zM8 21h8m-4-4v4',check:'m5 12 4 4L19 6',attention:'M12 8v5m0 3v.01M12 3 2 21h20Z'};
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),path=document.createElementNS('http://www.w3.org/2000/svg','path');
  for(const [key,value]of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'1.7','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'}))svg.setAttribute(key,value);
  path.setAttribute('d',paths[name]||paths.folder);svg.append(path);return svg;
}
function openAddFolder(){page('folders');const card=$('#add-folder-card');card.open=true;card.scrollIntoView({block:'start'});$('[name=id]',card).focus({preventScroll:true});}
$('#open-add-folder').addEventListener('click',openAddFolder);
function openFolder(id){
  page('folders');
  const item=[...$('#folders').children].find(value=>value.dataset.folder===id);
  if(!item)return;
  $('.folder-settings',item).open=true;
  const title=$('h2',item);title.tabIndex=-1;title.focus({preventScroll:true});item.scrollIntoView({block:'start'});
}
function folderState(folder,status){
  const phase=status.progress?.[folder.id];
  if(status.engine_ready===false)return 'Storage unavailable';
  if(phase?.phase==='blocked'||Object.keys(status.local_errors||{}).some(key=>key.endsWith(':'+folder.id)))return 'Needs attention';
  if(pausedCollections(status).includes(folder.id))return 'Paused';
  if(folder.mode==='vault'&&!folder.archive_targets?.length)return 'Choose a vault';
  if(phase?.phase==='scanning'||phase?.phase==='not-scanned')return 'Preparing files';
  return folder.mode==='vault'?'Vault backup':'Two-way sync';
}
function renderFolderOverview(status){
  const root=$('#folder-overview'),folders=status.collections||[];
  setText($('#folder-count'),String(folders.length));
  const signature=JSON.stringify([status.engine_ready,folders.map(folder=>[folder.id,folder.root,folderState(folder,status)])]);
  if(root.dataset.signature===signature)return;
  const focused=[...root.children].indexOf(document.activeElement);
  root.dataset.signature=signature;root.replaceChildren();
  if(!folders.length){root.append(node('p',status.engine_ready===false?'Reconnect storage to see your folders.':'Add a folder to start syncing or backing up your files.'));if(status.engine_ready!==false)root.append(button('Add your first folder',openAddFolder));return;}
  for(const folder of folders){
    const item=button('',()=>openFolder(folder.id),'folder-preview'),symbol=node('span',undefined,'folder-symbol'),copy=node('span',undefined,'folder-preview-copy');
    symbol.append(icon('folder'));copy.append(node('strong',folder.id),node('small',folderState(folder,status)+' · '+folder.root));
    item.classList.toggle('needs-attention',['Needs attention','Choose a vault','Storage unavailable'].includes(folderState(folder,status)));
    item.append(symbol,copy,icon('chevron'));
    item.setAttribute('aria-label','Manage '+folder.id+' · '+folderState(folder,status));root.append(item);
    if(root.children.length-1===focused)item.focus({preventScroll:true});
  }
}
function notice(text,error=false){const area=$('#notice');area.hidden=false;area.textContent=text;area.classList.toggle('error',error);}
function bytes(value){if(value===undefined)return 'N/A';const units=['B','KB','MB','GB','TB'];let unit=0;while(value>=1024&&unit<4){value/=1024;unit++;}return (unit?value.toFixed(value<10?1:0):value)+' '+units[unit];}
function date(value){return new Date(value*1000).toLocaleDateString(undefined,{month:'short',day:'numeric'});}
function pausedCollections(status){return Array.isArray(status.paused)?status.paused:Object.keys(status.paused||{}).filter(id=>status.paused[id]);}
async function api(path,value){const response=await fetch(path,{method:value===undefined?'GET':'POST',headers:value===undefined?{}:{'Content-Type':'application/json'},body:value===undefined?undefined:JSON.stringify(value),credentials:'same-origin'});const result=await response.json();if(!response.ok){const error=Error(result.message||result.error||'Local request failed');error.status=response.status;throw error;}return result;}
async function action(name,args={},button){if(button)button.disabled=true;try{const {id}=await api('/api/actions',{action:name,args});let job;for(let attempts=0;attempts<600;attempts++){try{job=await api('/api/jobs/'+id);}catch(error){if(error.status&&error.status<500)throw error;if(name==='updates.install')notice('Syncslop is restarting to finish the accepted update.');await new Promise(resolve=>setTimeout(resolve,500));continue;}if(job.state==='done')return job.result;if(job.state==='failed')throw Error(job.result.message||job.result.error);await new Promise(resolve=>setTimeout(resolve,500));}throw Error('This operation is still running. Your request is saved; check its progress before retrying.');}catch(error){notice(error.message,true);throw error;}finally{if(button)button.disabled=false;}}
function page(name,focus=false){
  const labels={overview:'Overview',folders:'Folders',recovery:'Recovery',archives:'Archives',setup:'Devices'};
  document.title='Syncslop · '+(labels[name]||'Overview');
  if(guideMode && name!==guidePage()) closeGuide(false);
document.querySelectorAll('[data-panel]').forEach(panel=>panel.hidden=panel.dataset.panel!==name);document.querySelectorAll('[data-page]').forEach(button=>{button.classList.toggle('active',button.dataset.page===name);if(button.dataset.page===name)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');});if(focus){const panel=$('[data-panel="'+name+'"]'),title=$('h1',panel);if(title){title.tabIndex=-1;title.focus({preventScroll:true});}window.scrollTo(0,0);}
if(name==='archives'&&authenticated){if(!archivesLoaded)loadArchives();if(!archiveOutboxLoaded)loadArchiveOutbox();if(!archiveDiscoveryLoaded)loadArchiveDiscovery();}}
document.querySelectorAll('[data-page],[data-go]').forEach(button=>button.addEventListener('click',()=>page(button.dataset.page||button.dataset.go,true)));
function row(title,detail){const element=node('div',undefined,'row'),info=node('div');info.append(node('div',title,'path'),node('p',detail));element.append(info);return element;}
function empty(root,text){root.replaceChildren(node('p',text));}
function button(text,handler,className='secondary'){const value=node('button',text,className);value.addEventListener('click',()=>Promise.resolve(handler(value)).catch(()=>{}));return value;}
function unconfiguredVaults(status){return (status.collections||[]).filter(folder=>folder.mode==='vault'&&!folder.archive_targets?.length);}
function peerError(id,peer,status){return peer.error||status.errors?.[id];}
function openPeer(id){
  page('setup');
  const item=[...$('#device-list').children].find(value=>value.dataset.peer===id);
  if(!item)return;
  item.open=true;const summary=$('summary',item);summary.focus({preventScroll:true});item.scrollIntoView({block:'start'});
}
function renderPeers(status){
  const root=$('#peers'),details=$('#device-list'),entries=Object.entries(status.peers||{});
  const signature=JSON.stringify([status.engine_ready,status.peers,status.errors,status.archive_targets_pending]);
  if(root.dataset.signature===signature)return;
  const active=document.activeElement,focusInDetails=details.contains(active),focused=active?.dataset.peer||active?.closest('[data-peer]')?.dataset.peer;
  const focusIndex=focusInDetails?[...active.closest('.peer-detail').querySelectorAll('summary,button')].indexOf(active):-1;
  const opened=new Set([...details.querySelectorAll('details[open]')].map(value=>value.dataset.peer));
  root.dataset.signature=signature;root.replaceChildren();details.replaceChildren();
  if(!entries.length){
    const message=status.engine_ready===false?'Reconnect storage to see paired devices.':'No devices paired yet.';
    empty(root,message);empty(details,message);return;
  }
  for(const [id,peer]of entries){
    const backups=status.archive_targets_pending?.[id]||0,error=peerError(id,peer,status),unshared=peer.unshared_collections||[];
    const waiting=peer.confirmed===false||peer.waiting||peer.pending||backups||error||unshared.length;
    const label=peer.confirmed===false?'Waiting for first connection':error?'Connection needs attention':unshared.length?'Folder setup needed':backups?'Awaiting backup receipt':waiting?'Waiting for device':'Paired';
    const counts=[];
    if(peer.pending)counts.push(peer.pending+' sync changes waiting');
    if(backups)counts.push(backups+' backup item'+(backups===1?'':'s')+' waiting');
    if(unshared.length)counts.push('Folders not shared here: '+unshared.join(', '));
    if(peer.received)counts.push(peer.received+' received');
    const supporting=[label,...counts].join(' · ');
    function rowContent(){
      const symbol=node('span',undefined,'folder-symbol'),copy=node('span',undefined,'folder-preview-copy');
      symbol.append(icon('device'));copy.append(node('strong',peerName(id,status)),node('small',supporting));
      return [symbol,copy,icon('chevron')];
    }
    const item=button('',()=>openPeer(id),'folder-preview device-preview');item.dataset.peer=id;
    item.classList.toggle('needs-attention',Boolean(waiting));item.append(...rowContent());
    item.setAttribute('aria-label','View '+peerName(id,status)+' · '+label);root.append(item);
    const detail=node('details',undefined,'peer-detail'),summary=node('summary',undefined,'folder-preview');
    detail.dataset.peer=id;detail.open=opened.has(id);summary.dataset.peer=id;summary.append(...rowContent());detail.append(summary);
    const body=node('div',undefined,'peer-detail-body');
    body.append(node('p',status.engine_ready===false?'Storage is unavailable. These are the saved pairing details.':peer.confirmed===false?'The pairing is saved, but these devices have not connected yet. Keep both awake on the same network. If this does not clear, pair them again with a new invitation.':'Paired with this device. Transfers retry automatically when the other device is reachable.','muted'));
    if(error)body.append(node('p','Last connection failed: '+error+'. Check that the device is running and reachable.','archive-error'));
    if(unshared.length)body.append(node('p','Folders not shared here: '+unshared.join(', ')+'. Add matching folders in two-way sync, or choose vault-only backup on the source.','muted'),button('Review folders',()=>page('folders',true),'text-button'));
    if(backups)body.append(button('Review backup receipts',()=>page('archives',true),'text-button'));
    const identity=node('p','Device ID: '+id,'muted device-id');body.append(identity);detail.append(body);details.append(detail);
    if(focused===id)(focusInDetails?(detail.querySelectorAll('summary,button')[focusIndex]||summary):item).focus({preventScroll:true});
  }
}
function peerName(id,status=latest){return id===status?.device_id?'This device':status?.peers?.[id]?.name||'Device '+String(id).slice(0,8);}
function archivePeerChoice(id,checked,status){
  const label=node('label',undefined,'checkbox archive-peer'),input=node('input'),copy=node('span');
  input.type='checkbox';input.value=id;input.checked=checked;
  copy.append(node('span',peerName(id,status)),node('small',id,'device-id'));
  label.append(input,copy);return label;
}
function renderFolders(status){
  const root=$('#folders'),signature=JSON.stringify([status.collections,Object.entries(status.peers||{}).map(([id,p])=>[id,p.name]),pausedCollections(status),status.progress,status.local_errors]);
  if(root.contains(document.activeElement)||root.dataset.dirty==='true'||root.dataset.signature===signature)return;
  const opened=new Set([...root.querySelectorAll('.folder-settings[open]')].map(detail=>detail.closest('[data-folder]').dataset.folder));
  root.dataset.signature=signature;root.replaceChildren();
  if(!(status.collections||[]).length)root.append(node('p','No folders added yet. Add an existing folder to begin.','muted'));
  for(const folder of status.collections||[]){
    const item=node('div',undefined,'card'),header=node('div',undefined,'section-row'),heading=node('div',undefined,'folder-heading'),symbol=node('span',undefined,'folder-symbol');symbol.append(icon('folder'));heading.append(symbol,node('h2',folder.id));header.append(heading);
    item.dataset.folder=folder.id;
    const paused=pausedCollections(status).includes(folder.id);
    header.append(button(paused?'Resume':'Pause',async b=>{await action(paused?'sync.resume':'sync.pause',{collection:folder.id},b);root.dataset.signature='';await refresh();},'text-button'));
    item.append(header,node('p',folder.root,'path folder-path'));
    const phase=status.progress?.[folder.id];
    const errors=Object.entries(status.local_errors||{}).filter(([key])=>key.endsWith(':'+folder.id)).map(([,value])=>String(value));
    item.append(node('p',phase?.phase==='blocked'?`Preparation needs attention · ${phase.blocked_path||folder.id}: ${phase.error||'Check available storage and folder access.'}`:errors.length?'Preparation needs attention · '+errors.join(' · '):paused?'Paused · transfers wait here':folder.mode==='vault'&&!folder.archive_targets?.length?'No vault selected. Choose a destination below; these files have no confirmed vault backup.':phase?.phase==='scanning'?`Preparing files · ${phase.scanned} found`:folder.mode==='vault'?'Vault backup · keep originals until receipts are confirmed.':'Two-way sync · changes are shared between matching folders.','muted folder-state'));
    const form=node('form',undefined,'folder-rules'),label=node('label','Skip these names or patterns, one per line'),area=node('textarea');
    area.rows=3;area.value=(folder.excludes||[]).join('\n');label.append(area);form.append(label);
    const modeLabel=node('label','Folder use'),mode=node('select');
    mode.setAttribute('aria-label','Folder use');
    for(const [value,text] of [['sync','Full sync (two-way)'],['vault','Vault backup only']]){const option=node('option',text);option.value=value;mode.append(option);}
    mode.value=folder.mode||'sync';modeLabel.append(mode);form.append(modeLabel);
    const bridgeLabel=node('label',undefined,'archive-choice'),bridge=node('input');bridge.type='checkbox';bridge.checked=folder.sender_bridge!==false;
    bridgeLabel.append(bridge,node('span','Keep a sender bridge copy'));
    const bridgeHelp=node('p',undefined,'muted');
    const updateBridge=()=>{bridge.disabled=mode.value!=='vault';if(bridge.disabled)bridge.checked=true;bridgeHelp.textContent=bridge.checked?'Keeps a local transfer copy so prepared photos can reach the vault even after the originals are deleted. Uses additional storage.':'Sends directly from the original photos, without an extra sender copy. Keep originals unchanged until every chosen vault confirms receipt. Earlier bridge copies are retained under their existing rules.';};
    mode.addEventListener('change',updateBridge);bridge.addEventListener('change',updateBridge);updateBridge();form.append(bridgeLabel,bridgeHelp);
    const targets=node('fieldset',undefined,'archive-targets');targets.append(node('legend','Archive every captured version to'));
    const selected=new Set(folder.archive_targets||[]),peerIds=[...new Set([...Object.keys(status.peers||{}),...selected])];
    if(!peerIds.length)targets.append(node('p','Pair a device to choose a vault destination.','muted'));
    for(const id of peerIds)targets.append(archivePeerChoice(id,selected.has(id),status));
    form.append(targets,node('p','Each destination must allow this device under Archives → Allow archives on this device. Versions wait here until the vault confirms receipt.','muted'),node('button','Save folder settings'));
    form.addEventListener('input',()=>{form.dataset.dirty='true';root.dataset.dirty='true';});
    form.addEventListener('change',()=>{form.dataset.dirty='true';root.dataset.dirty='true';});
    form.addEventListener('submit',async event=>{event.preventDefault();try{
      const archive_targets=[...targets.querySelectorAll('input:checked')].map(input=>input.value);
      if(folder.mode==='vault'&&mode.value==='sync'&&!confirm('Switch '+folder.id+' to two-way sync? Devices sharing this folder can apply file changes and deletions here. Existing vault archives remain retained.'))return;
      if(mode.value==='vault'&&!archive_targets.length&&(folder.mode!=='vault'||folder.archive_targets?.length)&&!confirm('No vault is selected for '+folder.id+'. New files will not be backed up to another device. Save anyway?'))return;
      const savedInput=JSON.stringify([area.value,archive_targets,mode.value,bridge.checked]);
      const collections=latest.collections.map(value=>value.id===folder.id?{...value,excludes:area.value.split('\n').map(value=>value.trim()).filter(Boolean),archive_targets,mode:mode.value,sender_bridge:bridge.checked}:value);
      await action('settings.save',{collections},$('button',form));form.dataset.dirty=String(savedInput!==JSON.stringify([area.value,[...targets.querySelectorAll('input:checked')].map(input=>input.value),mode.value,bridge.checked]));root.dataset.dirty=String([...root.querySelectorAll('form')].some(value=>value.dataset.dirty==='true'));root.dataset.signature='';notice('Folder settings saved. Archive transfers still need a receipt from each destination.');await refresh();
    }catch{}});
    const settings=node('details',undefined,'folder-settings');settings.open=opened.has(folder.id);settings.append(node('summary','Folder settings'),form);item.append(settings);root.append(item);
  }
  $('#storage-root').textContent=status.syncslop_root;
}
function updateAddFolderMode(){
  const form=$('#add-folder'),mode=$('[name=mode]',form),bridge=$('[name=sender_bridge]',form);
  bridge.disabled=mode.value!=='vault';
  $('#add-folder-mode-help').textContent=mode.value==='sync'?'Two-way sync shares changes and deletions. Add the same folder name on the other device. Sync needs a local transfer copy.':bridge.checked?'Vault-only backup keeps a local transfer copy. Originals can change after preparation; confirm vault receipts before relying on the backup.':'Sends directly from the originals, without an extra sender copy. Keep originals unchanged until every selected vault confirms receipt. Files and deletions on the vault do not sync back to this folder.';
}
$('#add-folder').addEventListener('change',updateAddFolderMode);
$('#add-folder').addEventListener('input',event=>{event.currentTarget.dataset.edited='true';});
updateAddFolderMode();
function renderAddFolderTargets(status){
  const root=$('#add-folder-targets'),signature=JSON.stringify(Object.entries(status.peers||{}).map(([id,p])=>[id,p.name]));
  if(root.dataset.signature===signature)return;
  const selected=new Set([...root.querySelectorAll('input:checked')].map(input=>input.value));root.dataset.signature=signature;root.replaceChildren(node('legend','Archive every captured version to'));
  if(!Object.keys(status.peers||{}).length)root.append(node('p','Pair the receiving laptop under Connect devices to choose it here.','muted'));
  for(const id of Object.keys(status.peers||{}))root.append(archivePeerChoice(id,selected.has(id),status));
}
function renderVaultSettings(status){
  const root=$('#vault-source-options'),form=$('#vault-sources-form');
  const signature=JSON.stringify([status.vault_sources,Object.entries(status.peers||{}).map(([id,p])=>[id,p.name])]);
  if(form.dataset.dirty!=='true'&&!form.contains(document.activeElement)&&root.dataset.signature!==signature){
    root.dataset.signature=signature;root.replaceChildren(node('legend','Devices allowed to deposit archives','sr-only'));
    const sources=new Set(status.vault_sources||[]),ids=[...new Set([...Object.keys(status.peers||{}),...sources])];
    if(!ids.length)root.append(node('p','Pair a device before allowing it to deposit archives.','muted'));
    for(const id of ids)root.append(archivePeerChoice(id,sources.has(id),status));
    $('#save-vault-sources').disabled=!ids.length;
  }
  const select=$('#archive-location'),selected=select.value;
  const optionsSignature=JSON.stringify(Object.entries(status.peers||{}).map(([id,p])=>[id,p.name]));
  if(select!==document.activeElement&&select.dataset.signature!==optionsSignature){
    select.dataset.signature=optionsSignature;select.replaceChildren(node('option','This device'));select.firstChild.value='';
    for(const id of Object.keys(status.peers||{})){const option=node('option',peerName(id,status));option.value=id;select.append(option);}
    if(selected&&!status.peers?.[selected]){const option=node('option',peerName(selected,status));option.value=selected;select.append(option);}
    select.value=selected;
  }
}
function renderArchiveSummary(status){
  if(status.engine_ready===false){$('#archive-outbox-summary').textContent='Reconnect storage to read archive receipt counts.';return;}
  const captured=status.archive_captured_count??0,pending=status.archive_pending_count??0,archived=status.archive_archived_count??0;
  $('#archive-outbox-summary').textContent=`${pending} items awaiting backup (including files waiting to prepare) · ${status.archive_discovery_pending_count||0} waiting to prepare · ${captured} prepared versions · ${archived} received by every selected vault`;
  const root=$('#archive-setup'),missing=unconfiguredVaults(status);root.hidden=!missing.length;
  if(missing.length)root.replaceChildren(node('h2','Choose a vault to start backup'),node('p',`No vault is selected for: ${missing.map(folder=>folder.id).join(', ')}. A sender copy alone is not a vault backup. Keep the originals.`),button('Choose vault in Folders',()=>openFolder(missing[0].id)));
}
function archiveIntegrity(record){
  const state=record.integrity;
  if(state==='corrupt')return 'Integrity check found damaged bytes. This copy needs repair.';
  if(state==='missing')return 'Saved receipt exists, but the stored file is missing.';
  const last=record.last_verified_at?'Last content verification: '+archiveTime(record.last_verified_at)+'.':'No recorded content verification date.';
  return last+(state==='needs_check'?' A content check is needed.':' Refreshing receipts does not run a new content check.');
}
async function loadArchiveDiscovery(){
  const request=++archiveDiscoveryRequest,root=$('#archive-discovery');
  $('#archive-discovery-refresh').disabled=true;$('#archive-discovery-prev').disabled=true;$('#archive-discovery-next').disabled=true;root.setAttribute('aria-busy','true');
  try{
    const result=await api('/api/archive-outbox?'+new URLSearchParams({offset:String(archiveDiscoveryOffset),limit:String(archivePageSize)}));if(request!==archiveDiscoveryRequest)return;
    const records=result.discovery_records||[],total=result.discovery_total??result.discovery_pending_count??0;archiveDiscoveryLoaded=true;
    if(!records.length)empty(root,'No files waiting to prepare on this page.');else{root.replaceChildren();for(const record of records){root.append(row(record.path,`${bytes(record.size)} · ${record.state==='source_unavailable'?'Original unavailable. This file has not been backed up.':record.error||'Waiting for a reachable vault. Keep the original.'}`));}}
    archivePagination('archive-discovery',archiveDiscoveryOffset,records.length,total);
  }catch(error){if(request!==archiveDiscoveryRequest)return;archiveDiscoveryLoaded=false;empty(root,'Could not load waiting photos: '+error.message);$('#archive-discovery-prev').disabled=archiveDiscoveryOffset===0;}
  finally{if(request===archiveDiscoveryRequest){root.removeAttribute('aria-busy');$('#archive-discovery-refresh').disabled=false;}}
}
function archiveTime(value){const parsed=new Date(Number(value)*1000);return Number.isFinite(parsed.getTime())?parsed.toLocaleString(): 'Time unavailable';}
function archiveProvenance(record){
  const info=node('div',undefined,'archive-provenance');
  info.append(node('p',`${bytes(record.size)} · captured ${archiveTime(record.captured_at)}`),node('p',`Source: ${peerName(record.source)} · Folder: ${record.collection||'Unknown'}`));
  const details=node('details',undefined,'archive-identifiers');details.append(node('summary','Version details'));
  for(const [label,value]of[['Source device',record.source],['Version',record.version_id],['SHA-256',record.digest]])details.append(node('p',`${label}: ${value||'Unavailable'}`,'path'));
  info.append(details);return info;
}
function archiveRestore(record,peer){
  const details=node('details',undefined,'archive-operation'),form=node('form'),label=node('label','Restore to a new file at this full path'),input=node('input');
  const resultArea=node('p',undefined,'muted');resultArea.hidden=true;resultArea.setAttribute('role','status');
  details.append(node('summary','Restore a copy'));input.type='text';input.name='target';input.required=true;input.autocomplete='off';input.placeholder='Full path to a new file';label.append(input);
  form.append(label,node('p','Choose an absolute file path outside Syncslop storage. Existing files are never overwritten. Restoring into a synced folder creates a new change.','muted'),node('button',peer?'Recover from this vault':'Restore new copy'),resultArea);
  form.addEventListener('submit',async event=>{event.preventDefault();try{
    const target=input.value.trim();if(!target){input.focus();return;}
    const args={id:record.id,target};if(peer)args.peer=peer;resultArea.hidden=false;resultArea.classList.remove('archive-error');resultArea.textContent='Restoring this version…';
    const result=await action('archive.restore',args,$('button',form));const message='Archive restored to '+(result.restored||result.target||target)+'.';resultArea.textContent=message;notice(message);
  }catch(error){resultArea.hidden=false;resultArea.classList.add('archive-error');resultArea.textContent=error.message;}});details.append(form);return details;
}
function archivePurge(record){
  const details=node('details',undefined,'archive-operation archive-purge'),form=node('form'),label=node('label','Type PURGE to confirm permanent deletion'),input=node('input');
  details.append(node('summary','Permanently delete this archive'));input.type='text';input.name='confirm';input.required=true;input.pattern='PURGE';input.autocomplete='off';input.spellcheck=false;input.setAttribute('aria-label','Type PURGE to permanently delete '+record.path);label.append(input);
  form.append(node('p','This removes this version from this vault permanently. Other vaults are unchanged. It cannot be undone, and the source will not automatically resend this purged archive.','muted'),label,node('button','Permanently delete archive','danger'));
  form.addEventListener('submit',async event=>{event.preventDefault();if(input.value!=='PURGE'){input.reportValidity();return;}try{
    await action('archive.purge',{record_ids:[record.id],confirm:'PURGE'},$('button',form));notice('Archive permanently deleted from this device.');await loadArchives();await refresh();
  }catch{}});details.append(form);return details;
}
function archivePagination(prefix,offset,length,total){
  $('#'+prefix+'-page').textContent=total?`${length?offset+1:0}–${Math.min(offset+length,total)} of ${total}`:'No versions';
  $('#'+prefix+'-prev').disabled=offset===0;$('#'+prefix+'-next').disabled=offset+length>=total||length===0;
}
async function loadArchives(){
  const request=++archiveRequest,peer=$('#archive-location').value,root=$('#archives'),state=$('#archive-browser-state');
  $('#archives-refresh').disabled=true;$('#archives-prev').disabled=true;$('#archives-next').disabled=true;root.setAttribute('aria-busy','true');state.classList.remove('archive-error');state.textContent='Loading stored versions…';
  $('#archive-location-help').textContent=peer?'Versions from this device stored on '+peerName(peer)+'. The vault must be reachable to browse or recover them. Permanent deletion is available only on the vault itself.':'Versions stored on this device, from permitted sources. Permanent deletion is available only here.';
  try{
    const query=new URLSearchParams({offset:String(archiveOffset),limit:String(archivePageSize)});if(peer)query.set('peer',peer);
    const result=await api('/api/archives?'+query);if(request!==archiveRequest)return;
    const records=result.records||[];archiveBrowserTotal=result.total??records.length;archivesLoaded=true;
    if(archiveOffset>=archiveBrowserTotal&&archiveOffset>0){archiveOffset=Math.max(0,Math.floor((archiveBrowserTotal-1)/archivePageSize)*archivePageSize);return await loadArchives();}
    if(!records.length)empty(root,peer?'No archived versions from this device on this vault.':'No archived versions stored on this device.');else{
      root.replaceChildren();for(const record of records){
        const item=node('article',undefined,'archive-record');item.append(node('h3',record.path||'Unknown path','path'),archiveProvenance(record));
        const available=record.available===true&&record.state==='retained';item.append(node('p',available?'Retained indefinitely on this vault':'Archive metadata retained; file bytes are unavailable','archive-availability'+(available?'':' archive-error')));
        item.append(node('p',archiveIntegrity(record),'muted'));
        if(available)item.append(archiveRestore(record,peer));if(!peer){item.append(button('Check file integrity',async b=>{const result=await action('archive.verify',{record_ids:[record.id],limit:1,max_bytes:record.size},b);await loadArchives();notice(result.checked_count?'File check finished. Review its integrity status.':'The file check is still pending.',!result.checked_count);},'secondary'),archivePurge(record));}root.append(item);
      }
    }
    state.textContent=`${archiveBrowserTotal} stored versions · loaded ${new Date().toLocaleTimeString()}`;
    archivePagination('archives',archiveOffset,records.length,archiveBrowserTotal);
  }catch(error){if(request!==archiveRequest)return;archivesLoaded=false;state.textContent='Could not load versions: '+error.message;state.classList.add('archive-error');empty(root,peer?'The selected vault could not be read. Check its connection, archive support, and receiving permissions.':'Archives could not be read. Reconnect this device storage and try again.');$('#archives-prev').disabled=archiveOffset===0;}
  finally{if(request===archiveRequest){root.removeAttribute('aria-busy');$('#archives-refresh').disabled=false;}}
}
function archiveReceipt(id,receipt){
  const labels={pending:'Waiting for receipt',archived:'Received by vault',purged:'Purged at vault',unsupported:'Vault not supported',paused:'Receiving paused',error:'Needs attention',source_unavailable:'Original unavailable'};
  const state=receipt.state||'pending',item=node('li',undefined,'archive-receipt'),header=node('div',undefined,'archive-receipt-heading');
  header.append(node('span',peerName(id),'path'),node('span',labels[state]||'Receipt not confirmed','receipt-state'+(state==='archived'?'':' waiting')));item.append(header);
  if(state==='archived'&&receipt.received_at)item.append(node('p','Received '+archiveTime(receipt.received_at),'muted'));
  if(receipt.integrity)item.append(node('p',archiveIntegrity(receipt),'muted'));
  if(receipt.error)item.append(node('p',String(receipt.error),'archive-error'));
  if(state==='source_unavailable')item.append(node('p','The original changed or disappeared before this vault confirmed receipt. This version is not protected here. Restore the original bytes to retry.','muted'));
  if(state==='purged')item.append(node('p','Explicitly deleted at this vault. No retained copy is confirmed here.','muted'));
  if(state==='unsupported')item.append(node('p','This device has not confirmed vault support. This version is not archived there.','muted'));
  if(state==='paused')item.append(node('p','Allow this source under Archives on the destination to accept deposits.','muted'));
  if(state==='archived')item.append(button('Browse this vault',()=>{$('#archive-location').value=id;archiveOffset=0;return loadArchives();},'text-button'));
  return item;
}
async function loadArchiveOutbox(){
  const request=++archiveOutboxRequest,root=$('#archive-outbox');$('#archive-outbox-refresh').disabled=true;$('#archive-outbox-prev').disabled=true;$('#archive-outbox-next').disabled=true;root.setAttribute('aria-busy','true');
  try{
    const result=await api('/api/archive-outbox?'+new URLSearchParams({offset:String(archiveOutboxOffset),limit:String(archivePageSize)}));if(request!==archiveOutboxRequest)return;
    const records=result.records||[];archiveOutboxTotal=result.total??result.captured_count??records.length;archiveOutboxLoaded=true;
    if(!records.length)empty(root,'No discovered versions on this page. Select archive destinations for a folder to begin.');else{
      root.replaceChildren();for(const record of records){
        const item=node('article',undefined,'archive-record'),targets=Object.entries(record.targets||{}),received=targets.filter(([,value])=>value.state==='archived').length;
        item.append(node('h3',record.path||'Unknown path','path'),archiveProvenance(record),node('p',targets.length?`${received} of ${targets.length} vault receipts confirmed`:'No vault receipts confirmed','archive-availability'+(targets.length&&received===targets.length?'':' archive-waiting')));
        if(record.sender_bridge===false)item.append(node('p',record.source_available===false?'Direct sending · original unavailable. Only confirmed vault receipts protect this version.':'Direct sending · no sender bridge copy. Keep the original until every vault confirms receipt.','muted'));
        const list=node('ul',undefined,'archive-receipts');for(const [id,receipt]of targets)list.append(archiveReceipt(id,receipt));item.append(list);root.append(item);
      }
    }
    archivePagination('archive-outbox',archiveOutboxOffset,records.length,archiveOutboxTotal);
  }catch(error){if(request!==archiveOutboxRequest)return;archiveOutboxLoaded=false;empty(root,'Could not load archive receipts: '+error.message);$('#archive-outbox-prev').disabled=archiveOutboxOffset===0;}
  finally{if(request===archiveOutboxRequest){root.removeAttribute('aria-busy');$('#archive-outbox-refresh').disabled=false;}}
}
$('#vault-sources-form').addEventListener('change',event=>{event.currentTarget.dataset.dirty='true';});
$('#vault-sources-form').addEventListener('submit',async event=>{event.preventDefault();const form=event.currentTarget;try{
  const vault_sources=[...$('#vault-source-options').querySelectorAll('input:checked')].map(input=>input.value);
  await action('settings.save',{vault_sources},$('#save-vault-sources'));form.dataset.dirty=String(JSON.stringify(vault_sources)!==JSON.stringify([...$('#vault-source-options').querySelectorAll('input:checked')].map(input=>input.value)));$('#vault-source-options').dataset.signature='';notice('Archive receiving permissions saved. Existing archives remain retained.');await refresh();
}catch{}});
$('#archive-location').addEventListener('change',()=>{archiveOffset=0;loadArchives();});
$('#archives-refresh').addEventListener('click',()=>loadArchives());
$('#archive-discovery-refresh').addEventListener('click',()=>loadArchiveDiscovery());
$('#archive-discovery-prev').addEventListener('click',()=>{archiveDiscoveryOffset=Math.max(0,archiveDiscoveryOffset-archivePageSize);loadArchiveDiscovery();});
$('#archive-discovery-next').addEventListener('click',()=>{archiveDiscoveryOffset+=archivePageSize;loadArchiveDiscovery();});
$('#archive-outbox-refresh').addEventListener('click',()=>loadArchiveOutbox());
$('#archives-prev').addEventListener('click',()=>{archiveOffset=Math.max(0,archiveOffset-archivePageSize);loadArchives();});
$('#archives-next').addEventListener('click',()=>{archiveOffset+=archivePageSize;loadArchives();});
$('#archive-outbox-prev').addEventListener('click',()=>{archiveOutboxOffset=Math.max(0,archiveOutboxOffset-archivePageSize);loadArchiveOutbox();});
$('#archive-outbox-next').addEventListener('click',()=>{archiveOutboxOffset+=archivePageSize;loadArchiveOutbox();});
function recoveryChanged(root,value){const signature=JSON.stringify(value);if(root.dataset.signature===signature)return false;root.dataset.signature=signature;return true;}
function trashRestore(record){
  const controls=node('div',undefined,'trash-controls'),actions=node('div',undefined,'actions'),details=node('details'),form=node('form'),label=node('label','New name within '+record.collection),input=node('input'),result=node('p',undefined,'archive-error');
  result.hidden=true;result.setAttribute('role','status');input.required=true;input.name='target';input.placeholder='photos/restored-photo.jpg';input.autocomplete='off';label.append(input);
  async function restore(target,b){try{
    const args={id:record.id};if(target)args.target=target;
    const saved=await action('trash.restore',args,b);result.hidden=true;notice('Restored '+(saved.restored||record.path)+'. It will sync when the other device is reachable.');await refresh();
  }catch(error){result.hidden=false;result.textContent=error.message;details.open=true;input.focus();}}
  actions.append(button('Restore',b=>restore(null,b)),button('Delete copy',async b=>{if(!confirm('Delete this recovery copy from local trash?'))return;await action('trash.purge',{record_ids:[record.id],expired_only:false},b);await refresh();},'danger'));
  details.append(node('summary','Restore with a different name'));
  form.append(label,node('p','Use a relative file path in this folder. Existing files are never overwritten.','muted'),node('button','Restore new copy'));
  form.addEventListener('submit',event=>{event.preventDefault();if(input.value.trim())restore(input.value.trim(),$('button',form));});details.append(form);controls.append(actions,details,result);return controls;
}
// A review remains bound to the paired server and the exact sequence of pages.
const versionBox=$('#version-review');
let versionRequest=0;
for(const panel of [$('#server-overview'),$('#server-folders')]){
  panel.addEventListener('click',event=>{
    const collection=event.target.closest('[data-conflicts]')?.dataset.conflicts;
    if(collection)reviewVersions(collection);
  });
}
async function reviewVersions(collection,operation='list',args={}){
  const request=++versionRequest;
  page('recovery',true);
  versionBox.hidden=false;
  versionBox.replaceChildren(node('h2',collection+' · File conflicts'),node('p',
    operation==='resolve'?'Saving your choice…':'Checking both devices…'));
  versionBox.scrollIntoView({block:'start'});
  const back=button('Refresh conflicts',()=>reviewVersions(collection));
  try{
    const data=await api('/api/coordinator/conflicts/'+operation,{collection,...args});
    if(request!==versionRequest)return;
    versionBox.lastChild.remove();
    if(operation==='resolve'){
      if(!data.resolved)throw Error('No confirmation received.');
      versionBox.append(node('p',data.copy?'The '+data.original+' version will be used for '+data.path+'. The '+data.copy.device+' version is saved as '+data.copy.path+'.'
        :'Choice saved for '+data.path+'. Check both devices after sync.'),back);
      lastPoll=0;
      return;
    }
    if(operation==='list'){
      if(!data.items.length)versionBox.append(node('p','No file conflicts reported. Check server deletions and device connectivity for other warnings.'));
      if(data.more)versionBox.append(node('p','Showing '+data.items.length+' of '+data.total+'. Refresh after resolving files.'));
      for(const item of data.items){
        const entry=row(item.path,({git:'Git metadata · reconcile the repository with Git. Syncslop will leave these files alone.',
          lock_file:'Close the document on both devices before reviewing the lock.',
          types_differ:'A file and folder share a name. Rename one on its device first.',
          deleted_on_phone:'Deleted on phone',deleted_on_laptop:'Deleted on laptop',
          created_on_both:'Created on both devices'})[item.reason]||'Changed on both devices');
        if(item.resolvable&&!item.git_repository)entry.append(button('Compare',()=>reviewVersions(collection,'compare',{id:item.id})));
        versionBox.append(entry);
      }
      versionBox.append(back);
      return;
    }
    versionBox.append(node('h3',data.path,'path'));
    const both=data.current&&data.resolvable&&!data.git_repository&&data.action==='both';
    if(both)versionBox.append(node('p','Choose the version to use on both devices. The other one is saved beside it as a copy.'));
    const sides=['laptop','phone'],newest=data.laptop.modified_at===data.phone.modified_at?null:Math.max(...sides.map(side=>data[side].modified_at||0));
    for(const side of sides){
      const file=data[side],other=side==='phone'?'laptop':'phone';
      const entry=row(side==='phone'?'Phone':'Laptop',file.kind==='file'?
        bytes(file.size)+' · changed '+new Date(file.modified_at*1000).toLocaleString()+(file.modified_at===newest?' · Newer':''):file.kind||'Missing');
      versionBox.append(entry);
      if(both)choice('Use the '+side+' version',side,'Both devices will have the '+side+' version. The '+other+' version is saved first as:\n'+
        data.copy_names[other],entry);
    }
    function choice(label,original=null,detail='This change will sync to both devices.',root=versionBox){
      root.append(button(label,()=>{
        if(!confirm(label+'?\n'+data.path+'\n\n'+detail))return;
        return reviewVersions(collection,'resolve',{id:data.id,keep:data.action,original,
          expected:{laptop:data.laptop.sha256,phone:data.phone.sha256}});
      }));
    }
    if(!data.current||!data.resolvable||data.git_repository)versionBox.append(node('p','These versions cannot be changed here. Refresh after the next sync.'));
    else if(data.action==='restore')choice('Restore the missing copy');
    else if(data.action==='remove_lock')choice('Remove leftover lock',null,'Only continue if the document is closed on both devices.');
    versionBox.append(back);
  }catch(error){
    if(request!==versionRequest)return;
    versionBox.replaceChildren(node('p',operation==='resolve'?'Could not confirm your choice. Refresh before trying again.':error.message),back);
  }
}

let serverIdentity, reviewRequest=0, serverPages=[];
const reviewBox=$('#server-review'), serverMessage=$('#server-message');
let serverSync=null, serverError='', serverPoll=0, polling=false, lastPoll=0;
function hasServer(status){
  return Boolean(status.coordinator?.paired&&status.coordinator.server&&!/Android/i.test(navigator.userAgent));
}
async function pollServer(identity){
  const request=++serverPoll;
  polling=true;lastPoll=Date.now();
  try{
    const data=await api('/api/coordinator/status',{});
    if(request!==serverPoll)return;
    serverSync=data;serverError='';
  }catch(error){
    if(request!==serverPoll)return;
    serverSync=null;serverError=error.message;
  }finally{
    if(request===serverPoll){
      polling=false;
      if(latest?.coordinator?.server===identity)render(latest);
    }
  }
}
function renderServer(status){
  const active=hasServer(status), only=active&&!Object.keys(status.peers||{}).length;
  const home=$('#server-overview'),folders=$('#server-folders'),devices=$('#server-devices'),activity=$('#server-activity');
  for(const section of [home,folders,devices,activity])section.hidden=!active;
  $('#device-list').hidden=only;
  $('#peers').closest('.overview-secondary').hidden=only;
  $('#pending-count').closest('.metrics').hidden=only&&!status.trash_count&&!status.pending_apply&&!status.archive_pending_count&&!status.bridge_bytes;
  setText($('#folder-label'),active?'Local folders':'Folders');
  if(!active)return;
  const pause=$('#pause-all');
  if(!pause.disabled)pause.textContent=pause.textContent.startsWith('Resume')?'Resume local folders':'Pause local folders';
  const data=serverSync;
  const waiting=serverError||'Checking private server…';
  const reviews=data?.collections.filter(folder=>folder.review==='required')||[];
  setText($('#server-review-home'),reviews.length?'Review deletions · '+reviews.map(f=>f.name).join(', '):'Review server deletions');
  $('#server-review-home').classList.toggle('secondary',!reviews.length);
  const signature=JSON.stringify([serverIdentity,serverError,data]);
  if(home.dataset.signature===signature)return;
  home.dataset.signature=signature;
  const group=node('section'),links=node('section');
  group.append(node('h2','Server folders'));
  links.append(node('h2','Private network'));
  if(!data?.collections.length)group.append(node('p',data?.detail||waiting));
  for(const folder of data?.collections||[]){
    const state=folder.review==='approved'?'Approval saved · waiting for sync':
      folder.last_error||String(folder.state||'unknown').replaceAll('_',' ');
    const count=folder.pending_checks;
    const entry=row(folder.name,state+(count?' · '+count+' pending checks':''));
    const review=node('button','Review versions','secondary');
    review.dataset.conflicts=folder.name;
    entry.append(review);
    group.append(entry);
  }
  if(!data)links.append(node('p',waiting));
  for(const [key,label] of [['phone','Phone'],['laptop','Laptop']]){
    const device=data?.devices[key];
    if(!device)continue;
    links.append(row(label,device.worker_recent?'Connected · sync worker active':
      device.app_recent?'App connected · waiting for sync worker':device.online?'Connected':'No recent contact'));
  }
  home.replaceChildren(group,links);
  folders.replaceChildren(group.cloneNode(true),node('h2','Local folders'));
  devices.replaceChildren(links.cloneNode(true));
  activity.replaceChildren(node('h2','Server transfers'));
  if(!data?.deliveries.length)activity.append(node('p',data?'No recent server transfers reported.':waiting));
  for(const item of data?.deliveries||[]){
    const when=item.ended||item.started;
    activity.append(row(item.path,item.source+' → '+item.destination+' · '+item.state+
      (when?' · '+new Date(when*1000).toLocaleString():'')));
  }
  activity.append(node('h2','Local transfers'));
}

function serverState(status){
  const link=status.coordinator||{}, identity=link.paired?link.server:'';
  const phone=/Android/i.test(navigator.userAgent);
  $('#server-section').hidden=phone;
  $('#server-link').hidden=phone;
  if(identity!==serverIdentity){
    ++versionRequest; versionBox.hidden=true; versionBox.replaceChildren();
    serverSync=null; serverError=''; ++serverPoll; polling=false; lastPoll=0;
  }
  if(identity&&!phone&&!polling&&Date.now()-lastPoll>=9000)pollServer(identity);
  if(identity===serverIdentity)return;
  $('#server-refresh').disabled=false;
  serverIdentity=identity; ++reviewRequest; serverPages=[];
  reviewBox.replaceChildren(); serverMessage.textContent='';
  $('#server-pair-state').textContent=identity?'Paired with '+identity:link.message||'Connect a private server to review its deletions here.';
  $('#server-address').value=identity||'';
  $('#server-code').value='';
  $('#server-review-home').hidden=phone||!identity;
  $('#server-refresh').hidden=!identity;
  $('#server-connect').hidden=Boolean(identity);
  $('#server-link').open=false;
}
function startServerReview(){
  page('recovery',true);
  $('#server-section').scrollIntoView({block:'start'});
  serverRequest('list',{});
}
$('#server-review-home').addEventListener('click',startServerReview);
$('#server-refresh').addEventListener('click',startServerReview);
$('#server-connect').addEventListener('click',()=>{
  page('setup',true);$('#server-link').open=true;$('#server-address').focus();
});
$('#server-pair').addEventListener('submit',async event=>{
  event.preventDefault();
  const submit=$('button',event.target);
  submit.disabled=true;
  const result=$('#server-pair-message');
  result.textContent='Connecting…';
  try{
    const paired=await api('/api/coordinator/pair',{server:$('#server-address').value.trim(),code:$('#server-code').value.trim()});
    serverState({coordinator:paired});
    result.textContent='Server connected.';
    await refresh();startServerReview();
  }catch(error){result.textContent=error.message;}
  finally{submit.disabled=false;$('#server-code').value='';}
});
async function serverRequest(method,args){
  const request=++reviewRequest;
  const refreshButton=$('#server-refresh');
  refreshButton.disabled=true;
  reviewBox.replaceChildren();
  serverMessage.textContent=method==='approve'?'Sending approval…':'Checking the server…';
  try{
    const data=await api('/api/coordinator/deletions/'+method,args);
    if(request!==reviewRequest)return;
    serverMessage.textContent='';
    if(method==='list'){
      serverPages=[];
      if(!data.collections.length)serverMessage.textContent='No pending server deletions.';
      for(const collection of data.collections){
        reviewBox.append(button('Review '+collection,()=>serverRequest('review',{collection,offset:0})));
      }
    }else if(method==='review'){
      if(!args.offset)serverPages=[];
      serverPages.push(data);showServerPage(serverPages.length-1);
    }else{
      serverPages=[];
      serverMessage.textContent='Approval saved for '+data.collection+' · Batch '+data.plan_id.slice(0,8)+'. Sync will recheck this batch. A different batch needs its own review.';
      lastPoll=0;
    }
  }catch(error){
    if(request===reviewRequest){
      serverPages=[];
      serverMessage.textContent=(method==='approve'?'Approval could not be confirmed. Refresh before retrying. ':'')+error.message;
    }
  }finally{if(request===reviewRequest)refreshButton.disabled=false;}
}
function showServerPage(index){
  const plan=serverPages[index], {collection,total,plan_id,plan_sha256}=plan;
  reviewBox.replaceChildren(node('h3',collection+' · Batch '+plan_id.slice(0,8),'path'));
  const start=serverPages[index-1]?.next_offset||0;
  serverMessage.textContent=plan.approved?'Already approved. Waiting for sync.':total?'Check each path and destination before approving the entire list.':'No files to delete.';
  if(total)reviewBox.append(node('p',`${start+1}–${start+plan.deletions.length} of ${total}`));
  for(const entry of plan.deletions)reviewBox.append(row(entry.path,entry.device+' · '+entry.kind));
  const actions=node('div',undefined,'actions');
  if(index)actions.append(button('Previous page',()=>showServerPage(index-1)));
  if(plan.next_offset!==null){
    actions.append(button('Next page',()=>serverPages[index+1]?showServerPage(index+1):serverRequest('review',{collection,offset:plan.next_offset})));
  }else if(!plan.approved&&total){
    actions.append(button('Approve listed deletions',()=>{
      if(confirm(`Allow the next sync to delete all ${total} listed items in ${collection} on the devices shown?`))
        return serverRequest('approve',{collection,plan_id,plan_sha256,confirm:plan_id});
    }));
  }
  reviewBox.append(actions);
  $('#server-section').scrollIntoView({block:'start'});
}
const recoveryOffsets={holds:0,conflicts:0};
function recoveryPager(key,total){
  const controls=$('#'+key+'-pages'),offset=recoveryOffsets[key];
  controls.hidden=total<=100&&!offset;
  if(controls.hidden)return;
  const move=delta=>{recoveryOffsets[key]=Math.max(0,offset+delta);refresh();};
  const prev=button('Previous',()=>move(-100)),next=button('Next',()=>move(100));
  prev.disabled=!offset;next.disabled=offset+100>=total;
  controls.replaceChildren(prev,node('span',offset>=total?'No more items':`${offset+1}–${Math.min(offset+100,total)} of ${total}`),next);
}

// Choosing between versions decides what a file contains, so it also speaks Spanish.
const spanish=/^es\b/i.test(navigator.language||'');
const versionText={
  title:['Choose a version','Elige una versión'],
  noConflicts:['No conflicting files.','No hay archivos con versiones distintas.'],
  thisDevice:['This device','Este dispositivo'],
  help:['Different content on each device. Choose which one to use everywhere.','El contenido es distinto en cada dispositivo. Elige cuál usar en todos.'],
  deleted:['Deleted there','Eliminado ahí'],folder:['Folder','Carpeta'],
  saved:['saved here ','guardado aquí el '],
  here:['the file on this device now','es el archivo que está ahora en este dispositivo'],
  use:['Use this version','Usar esta versión'],
  remove:['Delete the file','Eliminar el archivo'],
  confirmUse:['Use this version on every device sharing the folder?','¿Usar esta versión en todos los dispositivos que comparten la carpeta?'],
  confirmRemove:['Delete this file on every device sharing the folder?','¿Eliminar este archivo en todos los dispositivos que comparten la carpeta?'],
  trash:['A file it replaces goes to the trash of the device that has it and can be restored for 30 days.','El archivo reemplazado va a la papelera del dispositivo que lo tiene y se puede restaurar durante 30 días.'],
  chosen:['Version chosen. It will reach your other devices when they sync.','Versión elegida. Llegará a tus otros dispositivos cuando se sincronicen.'],
};
function say(key){return versionText[key][spanish?1:0];}
function conflictChoice(conflict,status){
  const item=node('div',undefined,'conflict');
  if(spanish)item.lang='es';
  item.append(node('div',conflict.collection+'/'+conflict.path,'path'),node('p',say('help')));
  for(const version of conflict.versions){
    const removed=version.kind==='deleted',name=version.origin===status.device_id?say('thisDevice'):peerName(version.origin,status);
    const detail=[removed?say('deleted'):version.kind==='directory'?say('folder'):bytes(version.size)];
    if(!removed&&version.saved_at)detail.push(say('saved')+new Date(version.saved_at*1000).toLocaleString());
    if(version.here&&!removed)detail.push(say('here'));
    const entry=row(name,detail.join(' · ')),use=button(say(removed?'remove':'use'),async b=>{
      if(!confirm([say(removed?'confirmRemove':'confirmUse'),conflict.collection+'/'+conflict.path,name+' · '+detail.join(' · '),say('trash')].join('\n\n')))return;
      await action('conflict.resolve',{collection:conflict.collection,path:conflict.path,version_id:version.id,
        expected_versions:conflict.versions.map(value=>value.id)},b);
      notice(say('chosen'));await refresh();
    });
    use.setAttribute('aria-label',use.textContent+' · '+name+' · '+conflict.path);
    entry.append(use);item.append(entry);
  }
  return item;
}
function renderRecovery(status){
  serverState(status);
  recoveryPager('holds',status.held_deletion_count||0);
  recoveryPager('conflicts',status.conflict_count||0);
  $('#conflicts-title').textContent=say('title');
  const approvals=$('#deletion-approvals');
  if(recoveryChanged(approvals,(status.held_deletions||[]).map(batch=>batch.id))){
    const opened=new Set([...approvals.querySelectorAll('details[open]')].map(detail=>detail.dataset.id));
    if(!(status.held_deletions||[]).length)empty(approvals,'No deletion batches awaiting approval.');else{
      approvals.replaceChildren();for(const batch of status.held_deletions){
        const item=row(batch.collection,`${batch.deletions.length} deletion${batch.deletions.length===1?"":"s"} paused for review`),detail=node('details');detail.dataset.id=batch.id;detail.open=opened.has(batch.id);detail.append(node('summary','Review exact paths'));
        for(const value of batch.deletions)detail.append(node('p',value.path,'path'));item.firstChild.append(detail);
        detail.append(button('Approve these deletions',async b=>{if(!confirm('Apply these exact deletions? Recoverable files will be kept in local trash.'))return;await action('deletions.approve',{id:batch.id},b);notice('Deletion batch approved.');await refresh();}));approvals.append(item);
      }
    }
  }
  const conflicts=$('#conflicts');
  if(recoveryChanged(conflicts,[status.device_id,status.conflicts||[]])){
    if(!(status.conflicts||[]).length)empty(conflicts,say('noConflicts'));else{
      conflicts.replaceChildren();for(const conflict of status.conflicts)conflicts.append(conflictChoice(conflict,status));
    }
  }
  const trash=$('#trash');
  if(recoveryChanged(trash,status.trash||[])){
    // Reuse unchanged records so polling and unrelated restores preserve typed paths.
    const previous=new Map([...trash.children].map(item=>[item.dataset.id,item]));trash.replaceChildren();
    if(!(status.trash||[]).length)empty(trash,'No retained files on this page.');else for(const record of status.trash){
      let item=previous.get(record.id);const signature=JSON.stringify(record);
      if(!item||item.dataset.signature!==signature){item=row(record.path,`${bytes(record.size)} · deleted ${date(record.deleted_at)} · expires ${date(record.expires_at)}`);item.dataset.id=record.id;item.dataset.signature=signature;item.append(trashRestore(record));}
      trash.append(item);
    }
  }
  const count=status.trash_count??status.trash?.length??0;$('#trash-page').textContent=count?`${trashOffset+1}–${Math.min(trashOffset+(status.trash||[]).length,count)} of ${count}`:'';$('#trash-prev').disabled=trashOffset===0;$('#trash-next').disabled=trashOffset+100>=count;
}
function renderIssues(status){
  const root=$('#sync-issues');root.replaceChildren();
  for(const [key,message]of Object.entries(status.local_errors||{}))root.append(row(key,String(message)));
  for(const retry of status.archive_scan_retries||[]){
    const path=retry.path?`${retry.collection}/${retry.path}`:retry.collection;
    root.append(row(path,`${retry.inventory?'Folder scan incomplete':'File waiting to be read'}. ${retry.error}. Syncslop will retry automatically.`));
  }
  for(const [id,phase]of Object.entries(status.progress||{}))if(phase.phase==='blocked')root.append(row(id,`${phase.blocked_path||'Folder preparation'}: ${phase.error||'Check folder access and available storage.'}`));
  for(const [key,message]of Object.entries(status.errors||{}))if(!status.peers?.[key]&&!status.local_errors?.[key])root.append(row(key,String(message)));
  if(status.archive_discovery_unavailable_count)root.append(row('Originals unavailable',`${status.archive_discovery_unavailable_count} files cannot be backed up. Open Archives for the affected paths.`));
  if(status.runtime_error)root.prepend(row('This device',String(status.runtime_error)));
  root.hidden=!root.children.length;
}
function renderFileActivity(activity){
  const transfers=$('#activity-transfers'), files=$('#activity-files');
  const signature=JSON.stringify(activity||null);
  if(transfers.dataset.signature===signature)return;
  transfers.dataset.signature=signature;
  transfers.replaceChildren(); files.replaceChildren();
  if(!activity){empty(transfers,'Transfer measurements unavailable.');return;}
  for(const [key,label] of [['sent','Sent'],['received','Received']]){
    const sample=activity[key];
    if(!sample?.last)continue;
    const rate=sample.seconds>0?bytes(sample.bytes/sample.seconds)+'/s average':'Rate unavailable';
    transfers.append(row(label,bytes(sample.bytes)+' since engine start · '+rate+' · '+sample.seconds.toFixed(2)+' s of payload requests · '+new Date(sample.last*1000).toLocaleString()));
  }
  if(!transfers.childElementCount)empty(transfers,'No payload transfers since engine start.');
  for(const file of activity.files||[]){
    files.append(row(file.path,file.collection+' · '+file.kind+(file.kind==='file'?' · '+bytes(file.size):'')));
  }
  if(!files.childElementCount)empty(files,'No recorded file changes.');
}
function render(status){
  renderFileActivity(status.activity);
  latest=status;$('#device-name').textContent=status.device_name||'This device';
  const peers=Object.values(status.peers||{}),collections=status.collections||[],archivePending=status.archive_pending_count||0;
  const pending=peers.reduce((sum,peer)=>sum+(peer.pending||0),0)+(status.pending_apply||0);
  const scanning=Object.values(status.progress||{}).some(value=>value.phase==='scanning'||value.phase==='not-scanned');
  const retry=status.archive_scan_retries?.[0];
  const blocked=Object.entries(status.progress||{}).find(([,phase])=>phase.phase==='blocked');
  const localIssue=Object.entries(status.local_errors||{})[0];
  const cause=retry?[retry.collection,retry.path].filter(Boolean).join('/')+' · '+retry.error
    :blocked?[blocked[0],blocked[1].blocked_path].filter(Boolean).join('/')+' · '+(blocked[1].error||'Check folder access.')
    :status.runtime_error||(localIssue?localIssue.join(' · '):'');
  const needsAttention=Boolean(retry)||Boolean(status.runtime_error)||Boolean(status.archive_discovery_unavailable_count)||Object.keys(status.local_errors||{}).length>0||Object.entries(status.errors||{}).some(([key])=>!status.peers?.[key])||Object.values(status.progress||{}).some(value=>value.phase==='blocked');
  $('#review-file-changes').hidden=!(status.held_deletion_count||status.held_deletions?.length||status.conflict_count||status.conflicts?.length);
  const paused=pausedCollections(status),allPaused=collections.length>0&&paused.length===collections.length;
  const waiting=pending>0||peers.some(peer=>peer.waiting),missing=unconfiguredVaults(status),unshared=peers.some(peer=>peer.unshared_collections?.length),connectionError=Object.entries(status.peers||{}).some(([id,peer])=>peerError(id,peer,status));
  $('#pending-count').textContent=pending+archivePending;$('#pending-detail').hidden=!(pending||archivePending);$('#pending-detail').textContent=`${pending} sync changes · ${archivePending} items awaiting backup`;
  $('#bridge-size').textContent=bytes(status.bridge_bytes);$('#trash-count').textContent=status.trash_count??status.trash?.length??0;
  $('#pause-all').textContent=!collections.length?'No synced folders':allPaused?'Resume sync':'Pause sync';
  const next=$('#sync-next');next.hidden=false;
  const summary=(title,detail,destination,label)=>{setText($('#sync-state'),title);setText($('#sync-detail'),detail);next.hidden=!destination;next.onclick=()=>page(destination);next.textContent=label||'';};
  if(scanning){
    const active=Object.values(status.progress).filter(value=>value.phase==='scanning'||value.phase==='not-scanned');
    const checked=active.reduce((total,value)=>total+(Number(value.scanned)||0),0);
    setText($('#scan-progress'),checked?checked+' files checked':'Checking files…');
  }
  $('#scan-progress').hidden=!scanning;$('#state-dot').classList.toggle('waiting',Boolean(waiting||archivePending||allPaused||needsAttention||missing.length||unshared||connectionError||status.conflict_count||status.conflicts?.length||status.held_deletion_count||status.held_deletions?.length));
  if(needsAttention)summary('Sync needs attention',cause||'Review the affected files below. Keep originals until their vault receipts are confirmed.','archives','Review backup details');
  else if(allPaused)summary('Sync paused','Transfers will continue when you resume. Keep original photos used for direct sending.','folders','Review paused folders');
  else if(missing.length)summary('Choose a vault to start backup',`No vault is selected for: ${missing.map(folder=>folder.id).join(', ')}. These folders are not backed up to another device. Choose the receiving laptop, then allow this source in Archives on that laptop.`,'folders','Choose a vault');
  else if(status.conflict_count||status.conflicts?.length)summary('Versions need your choice','Review the preserved versions before choosing which one to keep.','recovery','Review versions');
  else if(status.held_deletion_count||status.held_deletions?.length)summary('Deletions need approval','Review the exact paths before approving these deletions.','recovery','Review deletions');
  else if(archivePending)summary('Files waiting for backup',`${archivePending} items still await backup, including files waiting to prepare. ${connectionError?'A device could not be reached; check its connection and receiving permissions. ':''}Keep originals until every selected vault confirms receipt.`,'archives','Review backup receipts');
  else if(scanning)summary('Preparing your folders','Files are being checked and prepared for transfer. Keep the originals while backup is in progress.');
  else if(waiting)summary('Sync changes pending','Sync changes are waiting to be sent or applied. Check that the other device is running and reachable.');
  else if(connectionError)summary('Connection needs attention','A paired device could not be reached. See its last connection error below. Saved receipts remain available in Archives.','archives','Review backup receipts');
  else if(unshared){
    const backedUp=status.archive_archived_count>0&&status.archive_archived_count===status.archive_captured_count;
    summary(backedUp?'Backups confirmed':'Folder setup needed',backedUp?'Every prepared version has a vault receipt. Some two-way folders have no matching folder on a peer. See Devices for details.':'Some two-way folders have no matching folder on a paired device. See Devices below.',backedUp?'archives':'folders',backedUp?'Review backup receipts':'Review folder settings');
  }
  else if(!collections.length)summary(status.vault_sources?.length?'Archive vault ready':'Choose devices to back up here',status.vault_sources?.length?'Allowed devices may deposit versions here. Browse Archives to check stored copies.':'Pair the source device, then allow it under Archives to start receiving backups.','archives','Manage archives');
  else if(collections.every(folder=>folder.mode==='vault')){
    const captured=status.archive_captured_count||0,archived=status.archive_archived_count||0;
    summary(captured&&archived===captured?'Backups confirmed':captured?'Review backup receipts':'Ready to back up',`${archived} prepared versions have receipts from every selected vault. Only confirmed receipts establish a vault backup. Keep originals for any unconfirmed version.`,'archives','Review backup receipts');
  }else if(hasServer(status)&&!peers.length){
    summary(serverSync?.title||(serverError?'Private server unavailable':'Checking private server'),
      serverSync?.detail||serverError||'Checking phone and laptop activity…');
  }else summary(peers.length?'Sync queue clear':'Connect a device',peers.length?'':'Choose your network and pair a phone or laptop.',peers.length?null:'setup','Connect a device');
  if(missing.length&&next.textContent==='Choose a vault')next.onclick=()=>openFolder(missing[0].id);
  const confirmed=['Sync queue clear','Backups confirmed','Archive vault ready'].includes($('#sync-state').textContent);
  $('#state-dot').classList.toggle('ready',confirmed);
  $('#state-dot').replaceChildren(icon(confirmed?'check':$('#state-dot').classList.contains('waiting')?'attention':'folder'));
  renderPeers(status);renderPairing(status);renderFolders(status);renderFolderOverview(status);renderAddFolderTargets(status);renderRecovery(status);renderVaultSettings(status);renderArchiveSummary(status);renderIssues(status);renderAvailability(status);updateGuideProgress(status);renderServer(status);
}
let statusRequest=0;
const staleStatusMessage='Syncslop is temporarily unavailable. Reopen it from the phone if this continues.';
function setText(element,value){if(element.textContent!==value)element.textContent=value;}
async function refresh(){
  const request=++statusRequest;
  try{
    const params=new URLSearchParams();
    if(trashOffset)params.set('offset',trashOffset);
    for(const [key,value] of Object.entries(recoveryOffsets))if(value)params.set(key,value);
    const status=await api('/api/status'+(params.toString()?'?'+params:''));
    if(request!==statusRequest)return;
    authenticated=true;
    $('#signed-out').hidden=true;
    if($('#notice').textContent===staleStatusMessage)$('#notice').hidden=true;
    render(status);
    setText($('#status-checked'),'Updated at '+new Date().toLocaleTimeString([], {hour:'numeric',minute:'2-digit'}));
  }catch(error){
    if(request!==statusRequest)return;
    if(!authenticated){
      $('#signed-out').hidden=false;
      document.querySelectorAll('[data-panel]').forEach(panel=>panel.hidden=true);
    }else{
      setText($('#status-checked'),'Status may be out of date');
      if(guideMode&&guideStep<2)$('#guide-next').disabled=true;
      notice(staleStatusMessage,true);
    }
  }
}
function renderAvailability(status){const missing=status.engine_ready===false;const scanRetry=Boolean(status.archive_scan_retry_count||status.archive_scan_retries?.length||status.archive_discovery_unavailable_count||Object.values(status.progress||{}).some(progress=>progress.phase==='blocked'));$('#retry-storage').hidden=!(missing||scanRetry);setText($('#retry-storage'),missing?'Retry connected storage':'Retry scan');$('#pause-all').disabled=missing||!(status.collections||[]).length;$('#create-pairing').disabled=missing;if(missing){setText($('#sync-state'),'Waiting for this device storage');$('#sync-detail').textContent=status.runtime_error||'Reconnect the drive or storage card, then retry. Backup counts cannot be checked until storage returns.';$('#sync-next').hidden=true;$('#state-dot').classList.add('waiting');$('#state-dot').classList.remove('ready');$('#state-dot').replaceChildren(icon('attention'));$('#scan-progress').hidden=true;$('#pending-count').textContent='—';$('#pending-detail').hidden=false;$('#pending-detail').textContent='Reconnect storage to check waiting work.';$('#bridge-size').textContent='N/A';$('#trash-count').textContent='N/A';empty($('#trash'),'Reconnect storage to view recovery files.');delete $('#trash').dataset.signature;}}
$('#retry-storage').addEventListener('click',async event=>{try{const result=await action('sync.retry',{},event.target);if(!result.engine_ready)notice(result.message||'Storage is still unavailable.',true);await refresh();}catch{}});
$('#pause-all').addEventListener('click',async event=>{try{await action(event.target.textContent.startsWith('Resume')?'sync.resume':'sync.pause',{},event.target);await refresh();}catch{}});
$('#purge-expired').addEventListener('click',async event=>{try{await action('trash.purge',{expired_only:true},event.target);await refresh();}catch{}});
$('#trash-prev').addEventListener('click',()=>{trashOffset=Math.max(0,trashOffset-100);refresh();});$('#trash-next').addEventListener('click',()=>{trashOffset+=100;refresh();});
$('#add-folder').addEventListener('submit',async event=>{event.preventDefault();try{
  const form=new FormData(event.target),mode=form.get('mode'),archive_targets=[...$('#add-folder-targets').querySelectorAll('input:checked')].map(input=>input.value);
  if(mode==='vault'&&guideMode==='vault'&&guideStep===1&&!archive_targets.length){
    notice('Choose the device that will keep this backup.',true);return;
  }
  if(mode==='vault'&&!archive_targets.length&&!confirm('No vault is selected. This folder will not be backed up to another device until you choose one. Add it anyway?'))return;
  const folder={id:form.get('id'),root:form.get('root'),excludes:[],mode,sender_bridge:mode==='sync'||form.has('sender_bridge'),archive_targets};
  await action('settings.save',{collections:[...latest.collections,folder]},$('button',event.target));event.target.reset();delete event.target.dataset.edited;if(guideMode)$('[name=mode]',event.target).value=guideMode;$('#add-folder-targets').querySelectorAll('input').forEach(input=>input.checked=false);updateAddFolderMode();notice(mode==='vault'?'Vault-only folder added. Keep originals until every selected vault confirms receipt.':'Sync folder added. Add its shared name on the other device too.');await refresh();
  if(guideMode&&guideStep===1)focusGuide();
}catch{}});
function networkChoice(){const choice=$('input[name=choice]:checked').value;$('#existing-network').hidden=choice!=='existing';$('#headscale-options').hidden=!['connect','host'].includes(choice);$('#host-options').hidden=choice!=='host';$('#apply-network').hidden=true;$('#network-plan').hidden=true;}
document.querySelectorAll('input[name=choice]').forEach(input=>input.addEventListener('change',networkChoice));
function networkResult(result){const root=$('#network-result');root.replaceChildren(node('p',result.phase==='ready'?'Network ready. Continue with pairing.':result.error||'Saved progress. Complete the steps below, then apply setup again.'));for(const value of result.actions||[]){root.append(node('p',value.message||value.description||value.kind));const link=value.url||value.auth_url||value.login_url;if(link&&/^https:\/\//.test(link)){const anchor=node('a','Open sign-in page');anchor.href=link;anchor.target='_blank';anchor.rel='noreferrer noopener';root.append(anchor);}}}
$('#network-form').addEventListener('submit',async event=>{event.preventDefault();const form=new FormData(event.target),choice=form.get('choice');networkArgs={choice,server_url:form.get('server_url'),device_address:form.get('device_address'),local_network:form.has('local_network'),allow_install:['connect','host'].includes(choice),allow_login:['connect','host'].includes(choice),allow_host:choice==='host',replace_existing_login:form.has('replace_existing_login'),public_ip:form.get('public_ip'),public_ports_confirmed:form.has('public_ports_confirmed')};try{const plan=await action('network.plan',networkArgs,$('button',event.target));const root=$('#network-plan');root.replaceChildren();for(const step of plan.steps||[])root.append(node('p',step.description||step));for(const blocker of plan.blockers||[])root.append(node('p',blocker.description||blocker.message));if(!(plan.steps||[]).length&&!(plan.blockers||[]).length)root.append(node('p','Use the current network without replacing its settings.'));root.hidden=false;$('#apply-network').hidden=Boolean(plan.blockers?.length);}catch{}});
$('#apply-network').addEventListener('click',async event=>{try{const result=await action('network.apply',networkArgs,event.target);networkResult(result);await refresh();}catch{}});
$('#join-network').addEventListener('submit',async event=>{event.preventDefault();try{const form=new FormData(event.target);const result=await action('network.join',{code:form.get('code').trim(),replace_existing_login:form.has('replace_existing_login')},$('button',event.target));networkResult(result);await refresh();}catch{}});
$('#create-network-invite').addEventListener('click',async event=>{try{const result=await action('network.invite',{},event.target);$('#network-invite-code').value=result.code;$('#network-server-address').textContent=result.server_url;$('#network-invitation').hidden=false;}catch{}});
$('#approve-network').addEventListener('submit',async event=>{event.preventDefault();try{const result=await action('network.approve',{auth_id:new FormData(event.target).get('auth_id').trim()},$('button',event.target));if(result.approved){event.target.reset();notice('Device registration approved. Return to that device and pair its folders.');}}catch{}});
$('#copy-network-invite').addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('#network-invite-code').value);notice('Network invitation copied.');}catch{$('#network-invite-code').select();notice('Select and copy this network invitation.');}});
// Pairing data stays in these local controls. Sharing always passes only the
// selected code, never location.href (which may contain a browser login ticket).
function pairflowCode(text,kind){
  const code=text.trim();
  if(code.length>16000||!/^syncslop1:[A-Za-z0-9_-]+$/.test(code))throw Error('Paste a complete Syncslop pairing code, not a browser address.');
  let value;
  try{const raw=code.slice(10).replace(/-/g,'+').replace(/_/g,'/');value=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Uint8Array.from(atob(raw+'='.repeat((4-raw.length%4)%4)),c=>c.charCodeAt(0))));}catch{throw Error('This code is incomplete. Copy or share the complete code again.');}
  if(!value||value.version!==1||!['invite','reply'].includes(value.kind)||!/^([a-f0-9]{32})$/.test(value.ticket)||typeof value.device_name!=='string'||value.device_name.length>64||/[\u0000-\u001f\u007f]/.test(value.device_name))throw Error('This is not a supported pairing code.');
  if(kind&&value.kind!==kind)throw Error(kind==='invite'?'Paste an invitation here. Put replies under Reply from the other device.':'Paste the reply to your invitation here.');
  if(!Number.isInteger(value.expires)||value.expires<=Date.now()/1000||value.expires>Date.now()/1000+901)throw Error('This code expired. Create a new invitation.');
  return {...value,code};
}
function pairflowPreview(input,target,kind){
  if(!input.value.trim()){target.textContent=kind==='invite'?'Only accept an invitation from the person and device you expect.':'Review the reply from the device you invited, then finish pairing here.';return;}
  try{const value=pairflowCode(input.value,kind);target.textContent='Device name in this code: '+(value.device_name||'Other device')+'. Continue only if this is the person and device you expect.';}catch(error){target.textContent=error.message;}
}
for(const [formId,kind,reviewId,pasteId]of[['join-pairing','invite','invite-review','paste-pairing-invite'],['confirm-pairing','reply','reply-review','paste-pairing-reply']]){
  const form=$('#'+formId),input=$('[name=code]',form),review=$('#'+reviewId);
  input.addEventListener('input',()=>pairflowPreview(input,review,kind));
  $('#'+pasteId).addEventListener('click',async()=>{
    try{const text=await navigator.clipboard.readText();if(text.length>16000)throw Error('The copied text is too long for a pairing code.');input.value=text;pairflowPreview(input,review,kind);input.focus();}
    catch(error){input.focus();notice(error.name==='Error'?error.message:'Use Paste in the code field. Your browser could not read the clipboard.',true);}
  });
}
function pairflowShow(id,code){
  const value=pairflowCode(code,id==='invite'?'invite':'reply');
  $('#'+id+'-code').value=value.code;
  $('#'+id+'-expiry').textContent='Private code · expires at '+new Date(value.expires*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})+'. Share only with the device you want to pair.';
  $('#'+(id==='invite'?'invitation':'reply')).hidden=false;
  $('#share-'+id).hidden=typeof navigator.share!=='function';
}
// An accepted reply is not a working connection yet. These follow each side
// until the two devices have really exchanged an authenticated request.
let inviting=null,joining=null;
function pairflowConnected(id,status){return status.peers?.[id]?.confirmed===true;}
function renderPairing(status){
  if(inviting){
    const last=status.last_pairing?.ticket===inviting.ticket?status.last_pairing:null,progress=$('#invite-progress');
    progress.hidden=false;
    if(last?.peer_id&&pairflowConnected(last.peer_id,status)){
      setText(progress,'Connected to '+peerName(last.peer_id,status)+'. Next, choose or check your folders.');
      $('#invite-code').value='';$('#invitation').hidden=true;inviting=null;
    }else if(last?.peer_id){
      $('#invite-code').value='';$('#invitation').hidden=true;
      setText(progress,peerName(last.peer_id,status)+' accepted the invitation. Waiting for its first connection. Keep both devices awake.');
    }else if(last?.failed)setText(progress,'The other device answered, but this device could not save the pairing. Create another invitation.');
    else if(inviting.expires<=Date.now()/1000){
      setText(progress,'This invitation expired before a device joined. Create another one.');
      $('#invite-code').value='';$('#invitation').hidden=true;inviting=null;
    }else setText(progress,'Waiting for the other device to use this invitation.');
  }
  if(joining){
    const root=$('#join-progress'),text=$('#join-progress-text'),name=joining.name||'the other device',expired=joining.expires<=Date.now()/1000;
    root.hidden=false;
    if(pairflowConnected(joining.peer,status)){
      setText(text,'Connected to '+name+'. Next, choose or check your folders.');
      $('#retry-join').hidden=$('#use-reply').hidden=$('#reply').hidden=true;$('#reply-code').value='';joining=null;return;
    }
    const slow=!joining.accepted||Date.now()-joining.since>30000;
    setText(text,expired&&!joining.accepted?'The invitation expired before '+name+' confirmed. Create a new invitation there and join again.'
      :!joining.direct?'Reply ready. Return it to '+name+' to finish pairing.'
      :joining.retrying?'This device could not reach '+name+'. Syncslop keeps trying until the invitation expires. Check that both are awake on the same network. You can also return the reply code.'
      :!joining.accepted?'This device could not reach '+name+'. Check that both are awake on the same network, then try again. You can also return the reply code.'
      :slow?name+' accepted, but the first connection has not worked yet. Syncslop keeps trying while both devices are awake.'
      :name+' accepted. Checking the connection…');
    $('#retry-join').hidden=expired||!joining.direct||!slow;
    $('#use-reply').hidden=expired||!slow||!$('#reply').hidden;
  }
}
async function pairflowJoin(code,control){
  const invite=pairflowCode(code,'invite'),result=await action('pairing.import',{code:invite.code},control);
  // Older engines return only a reply. Then the manual step is the way.
  joining={code:invite.code,reply:result.reply,name:invite.device_name,peer:result.peer_id||invite.device_id,
    direct:invite.direct===true,accepted:result.delivered===true,retrying:result.retrying===true,expires:invite.expires,since:Date.now()};
  if(joining.accepted)$('#reply').hidden=true;else pairflowShow('reply',result.reply);
  await refresh();
}
$('#create-pairing').addEventListener('click',async event=>{try{const {code}=await action('pairing.create',{direct:true},event.target),invite=pairflowCode(code,'invite');pairflowShow('invite',code);inviting={ticket:invite.ticket,expires:invite.expires};await refresh();}catch(error){notice(error.message,true);}});
$('#join-pairing').addEventListener('submit',async event=>{event.preventDefault();const form=event.target;try{await pairflowJoin(new FormData(form).get('code'),$('[type=submit]',form));form.reset();pairflowPreview($('[name=code]',form),$('#invite-review'),'invite');}catch(error){notice(error.message,true);}});
$('#retry-join').addEventListener('click',async event=>{if(joining)try{await pairflowJoin(joining.code,event.target);}catch(error){notice(error.message,true);}});
$('#use-reply').addEventListener('click',()=>{if(joining)try{pairflowShow('reply',joining.reply);$('#use-reply').hidden=true;$('#reply-code').focus();}catch(error){notice(error.message,true);}});
$('#confirm-pairing').addEventListener('submit',async event=>{event.preventDefault();try{const {code}=pairflowCode(new FormData(event.target).get('code'),'reply');await action('pairing.confirm',{code},$('[type=submit]',event.target));event.target.reset();$('#invite-code').value='';$('#invitation').hidden=true;pairflowPreview($('[name=code]',event.target),$('#reply-review'),'reply');notice('Pairing saved. Syncslop now checks the connection.');await refresh();if(guideMode&&guideStep===0)focusGuide();}catch(error){notice(error.message,true);}});
for(const id of ['invite','reply']){
  $('#copy-'+id).addEventListener('click',async()=>{
    try{const {code}=pairflowCode($('#'+id+'-code').value);try{await navigator.clipboard.writeText(code);notice('Pairing code copied.');}catch{$('#'+id+'-code').select();notice('Select and copy this pairing code.');}}
    catch(error){notice(error.message,true);}
  });
  $('#share-'+id).addEventListener('click',async()=>{
    try{const {code}=pairflowCode($('#'+id+'-code').value);await navigator.share({text:code});}
    catch(error){if(error.name!=='AbortError')notice('Sharing is unavailable. Use Copy '+(id==='invite'?'invitation':'reply')+'.',true);}
  });
}
window.addEventListener('pagehide',()=>{for(const selector of ['#invite-code','#reply-code','#join-pairing [name=code]','#confirm-pairing [name=code]'])$(selector).value='';$('#invitation').hidden=true;$('#reply').hidden=true;inviting=joining=null;});
function showUpdate(result,args={}){const root=$('#update-status');root.replaceChildren(node('p',result.message||'Selected release verified.'));if(result.available)root.append(button('Install verified update',async b=>{await action('updates.install',args,b);notice('Installing update. Reopen Syncslop after its startup check.');}));}
$('#check-updates').addEventListener('click',async event=>{try{showUpdate(await action('updates.check',{},event.target));}catch{}});
$('#update-channel').addEventListener('submit',async event=>{event.preventDefault();try{const args={channel_url:new FormData(event.target).get('url')};showUpdate(await action('updates.check',args,$('button',event.target)),args);}catch{}});
$('#upload-update').addEventListener('submit',async event=>{event.preventDefault();const submit=$('button',event.target);submit.disabled=true;try{const form=new FormData(event.target),metadata=form.get('metadata'),bundle=form.get('bundle');if(!metadata.size||metadata.size>65536||!bundle.size||bundle.size>32*1024*1024)throw Error('Choose release information under 64 KB and its app bundle under 32 MB.');const staged=await action('updates.stage',{metadata:JSON.parse(await metadata.text())});const response=await fetch('/api/update-upload/'+staged.upload_id,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:bundle,credentials:'same-origin'});if(!response.ok)throw Error('The update upload was interrupted. Select the files again.');const args={upload_id:staged.upload_id};showUpdate(await action('updates.check',args),args);}catch(error){notice(error.message,true);}finally{submit.disabled=false;}});
// A mode from the Android handoff is navigation only. Existing folder rules
// change only through their normal, explicitly submitted forms.
let guideMode='', guideStep=0;
const guideContent={
  sync:[
    ['Connect the other device','Open Syncslop on both devices. For a first sync at home, connect both to the same Wi-Fi and choose the direct Wi-Fi option on both. Then create an invitation here and paste it on the other device.'],
    ['Choose a folder to sync','Start with the files folder already listed on both devices. To share another folder, add it on each device with the same folder name and choose Full sync (two-way). Edits and deletions travel in both directions.'],
    ['Check your first sync','Put a small test file in the shared folder on one device. Open that file from the matching folder on the other device. Keep both devices awake and connected until it appears.'],
  ],
  vault:[
    ['Connect the backup device','Open Syncslop on this phone and the device that will keep copies. For a first backup at home, join the same Wi-Fi on both and choose the direct Wi-Fi option. Then create an invitation here and paste it on the other device.'],
    ['Choose what to back up','On the receiving device, open Archives, select this phone under Allow archives on this device, and save. On this phone, add or edit your folder, choose Vault backup only, select the receiving device, and save.'],
    ['Check your first backup','Take a test photo or add a small test file. Find it under Versions sent from this device and check for Received by vault. Then restore and open a test copy on the receiving device. Keep your originals until every selected vault confirms receipt.'],
  ],
};
function guidePage(){
  return ['setup','folders',guideMode==='vault'?'archives':'overview'][guideStep];
}
function jumpTo(target){
  const element=$(target);
  if(element.tagName==='DETAILS')element.open=true;
  const heading=element.querySelector('h2, summary')||element;
  if(!heading.matches('button, summary'))heading.tabIndex=-1;
  heading.focus({preventScroll:true});
  element.scrollIntoView({block:'start'});
}
function updateGuideProgress(status){
  if(!guideMode)return;
  const peers=Object.values(status.peers||{}),paired=peers.some(peer=>peer.confirmed!==false);
  const folders=status.collections||[];
  const saved=guideMode==='vault'
    ? folders.some(folder=>folder.mode==='vault'&&folder.archive_targets?.length)
    : folders.some(folder=>folder.mode!=='vault');
  const next=$('#guide-next');
  next.disabled=guideStep<2&&(status.engine_ready===false||(guideStep===0?!paired:!saved));
  const text=status.engine_ready===false?'Reconnect device storage to continue.'
    :guideStep===0?(paired?'A connected device is listed.':peers.length?'Waiting for the first connection to the paired device.':'Pair a device to continue.')
    :guideStep===1?(saved?'Folder settings are saved.':guideMode==='vault'?'Save a folder with a backup destination to continue.':'Save a folder in Full sync to continue.')
    :'';
  setText($('#guide-status'),text);
}
function showGuideStep(focus=true){
  const [title,detail]=guideContent[guideMode][guideStep];
  const root=$('#phone-guide'),actions=$('#guide-actions');
  root.hidden=false;
  document.body.classList.add('phone-guide-active');
  setText($('#guide-progress'),(guideMode==='vault'?'Vault backup':'Full sync')+' · Step '+(guideStep+1)+' of 3');
  setText($('#guide-title'),title);
  setText($('#guide-detail'),detail);
  actions.replaceChildren();
  if(guideStep===0){
    actions.append(button('Choose Wi-Fi or another network',()=>jumpTo('#guide-network')),
      button('Pair a device',()=>jumpTo('#guide-pair')),
      button('I have an invitation',()=>jumpTo('#join-pair-card')));
  }else if(guideStep===1){
    const form=$('#add-folder');
    if(form.dataset.edited!=='true')$('[name=mode]',form).value=guideMode;
    updateAddFolderMode();
    actions.append(button('Add an existing folder',()=>jumpTo('#add-folder-card')));
    if(guideMode==='vault'){
      actions.append(button('Use Camera folder',()=>{
        const rootField=$('[name=root]',form),nameField=$('[name=id]',form);
        if(rootField.value||nameField.value){jumpTo('#add-folder-card');return;}
        rootField.value='/storage/emulated/0/DCIM/Camera';
        nameField.value='camera';
        $('[name=mode]',form).value='vault';
        form.dataset.edited='true';
        updateAddFolderMode();
        jumpTo('#add-folder-card');
      }));
      actions.append(node('p','If the Camera folder cannot be read, allow Files and media for Termux in Android settings and try again.','muted'));
    }
  }else if(guideMode==='vault'){
    actions.append(button('Find backup receipts',()=>jumpTo('#guide-receipts')));
  }
  $('#guide-back').hidden=guideStep===0;
  $('#guide-next').textContent=guideStep===2?'I checked the test file':'Continue';
  updateGuideProgress(latest);
  try{sessionStorage.setItem('syncslop-phone-guide',JSON.stringify([guideMode,guideStep]));}catch{}
  page(guidePage());
  if(focus){
    if(!$('#notice').classList.contains('error'))$('#notice').hidden=true;
    focusGuide();
  }
}
function focusGuide(){
  window.scrollTo(0,0);
  $('#guide-title').focus({preventScroll:true});
}
function closeGuide(showOverview=true){
  guideMode='';
  $('#phone-guide').hidden=true;
  document.body.classList.remove('phone-guide-active');
  try{sessionStorage.removeItem('syncslop-phone-guide');}catch{}
  if(showOverview){page('overview');window.scrollTo(0,0);}
}
$('#guide-exit').addEventListener('click',()=>closeGuide());
$('#guide-back').addEventListener('click',()=>{if(guideStep>0){guideStep--;showGuideStep();}});
$('#guide-next').addEventListener('click',()=>{
  if(guideStep===2){closeGuide();return;}
  guideStep++;showGuideStep();
});
const darkPreference=matchMedia('(prefers-color-scheme: dark)');
let updateSystemAppearance;
function applyAppearance(fragment){
  if(updateSystemAppearance)darkPreference.removeEventListener('change',updateSystemAppearance);
  updateSystemAppearance=null;
  const modes=['system','light','dark'], accents=['icon','plum','copper'];
  let stored={};
  try{stored=JSON.parse(localStorage.getItem('syncslop-appearance')||'{}')||{};}catch{}
  const mode=fragment.get('appearance'), accent=fragment.get('accent');
  const flag=(name)=>fragment.has(name)?fragment.get(name)==='true':stored[name]===true;
  const selection={
    contrast:flag('contrast'), largeText:flag('largeText'),
    mode:modes.includes(mode)?mode:modes.includes(stored.mode)?stored.mode:'system',
    accent:accents.includes(accent)?accent:accents.includes(stored.accent)?stored.accent:'icon',
  };
  try{localStorage.setItem('syncslop-appearance',JSON.stringify(selection));}catch{}
  const renderTheme=()=>{
    document.documentElement.dataset.contrast=selection.contrast;
    document.documentElement.dataset.largeText=selection.largeText;
    $('#text-contrast').checked=selection.contrast;
    $('#larger-text').checked=selection.largeText;
    $('#display-theme').value=selection.mode;
    document.documentElement.dataset.theme=selection.mode==='system'?(darkPreference.matches?'dark':'light'):selection.mode;
    document.documentElement.dataset.accent=selection.accent;
    $('meta[name=theme-color]').content=document.documentElement.dataset.theme==='dark'?'#000000':'#FAFBFC';

  };
  renderTheme();
  if(selection.mode==='system'){
    updateSystemAppearance=renderTheme;
    darkPreference.addEventListener('change',updateSystemAppearance);
  }
}

for(const [id,key] of [['text-contrast','contrast'],['larger-text','largeText'],['display-theme','appearance']]){
  $('#'+id).addEventListener('change',event=>{
    const input=event.target;
    applyAppearance(new URLSearchParams([[key,input.type==='checkbox'?String(input.checked):input.value]]));
  });
}

async function enterFromLink(){
  const fragment=new URLSearchParams(location.hash.slice(1));
  const ticket=fragment.get('ticket'), mode=fragment.get('guide'), view=fragment.get('view');
  applyAppearance(fragment);
  if(ticket||mode||view||fragment.has('appearance')||fragment.has('accent')||fragment.has('contrast')||fragment.has('largeText'))history.replaceState(null,'',location.pathname);
  if(ticket){try{await api('/api/session',{ticket});}catch(error){notice(error.message,true);}}
  await refresh();
  if(authenticated){
    if(guideMode&&(view||ticket))closeGuide(false);
    if(guideContent[mode]&&['sync','vault'].includes(mode)){
      guideMode=mode;
      guideStep=Object.keys(latest.peers||{}).length?1:0;
    }else if(!ticket&&!view){
      try{
        const [saved,step]=JSON.parse(sessionStorage.getItem('syncslop-phone-guide')||'[]');
        if(['sync','vault'].includes(saved)&&[0,1,2].includes(step)){guideMode=saved;guideStep=step;}
      }catch{}
    }
    if(guideMode)showGuideStep(false);
    else if(view==='folders'){
      page('folders');
      const match=[...document.querySelectorAll('#folders [data-folder]')].find(item=>item.dataset.folder===fragment.get('folder'));
      if(match){
        const title=$('h2',match);
        title.tabIndex=-1;
        title.focus({preventScroll:true});
        match.scrollIntoView({block:'start'});
      }
    }else if(view==='recovery'){
      page('recovery',true);
    }else if(view==='devices'){
      if(Object.keys(latest.peers||{}).length){page('overview');jumpTo('#peers');}
      else page('setup');
    }else if(ticket)page('overview');
  }
}
async function boot(){
  await enterFromLink();
  window.addEventListener('hashchange',()=>{if(location.hash)enterFromLink();});
  setInterval(()=>{if(!document.hidden)refresh();},5000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
}
boot();
