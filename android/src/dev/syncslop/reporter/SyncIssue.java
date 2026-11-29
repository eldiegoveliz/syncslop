package dev.syncslop.reporter;

import org.json.JSONException;
import org.json.JSONObject;

final class SyncIssue {
 final String collection, path, kind, action, source, destination, related;
 final long bytes;
 final int attempts;
 final boolean excluded, paused;

 SyncIssue(JSONObject value) throws JSONException {
  collection=required(value,"collection",64);
  path=required(value,"path",640);
  kind=required(value,"kind",32);
  action=optional(value,"action",32);
  source=device(optional(value,"source",16));
  destination=device(optional(value,"destination",16));
  related=optional(value,"related",640);
  bytes=Math.max(0,value.optLong("bytes",0));
  attempts=Math.max(0,value.optInt("attempts",0));
  excluded=value.optBoolean("policy_excluded",false);
  paused=value.optBoolean("paused",false);
 }

 private static String required(JSONObject value,String name,int max) throws JSONException {
  String text=optional(value,name,max);
  if(text.isEmpty())throw new JSONException("Missing operation detail");
  return text;
 }

 private static String optional(JSONObject value,String name,int max) throws JSONException {
  if(!value.has(name))return "";
  Object field=value.get(name);
  if(!(field instanceof String))throw new JSONException("Invalid operation detail");
  String text=(String)field;
  if(text.length()>max)throw new JSONException("Operation detail is too long");
  // Keep the exact file path for copying. Reject control characters and render
  // directional controls as escapes so a path cannot impersonate its route.
  StringBuilder safe=new StringBuilder();
  for(int i=0;i<text.length();i++){
   char cp=text.charAt(i);
   if(Character.isISOControl(cp))throw new JSONException("Invalid operation text");
   if(cp==0x061c||cp==0x200e||cp==0x200f||(cp>=0x202a&&cp<=0x202e)||(cp>=0x2066&&cp<=0x2069))
    safe.append(String.format(java.util.Locale.ROOT,"\\u%04x",(int)cp));
   else safe.append(cp);
  }
  return safe.toString();
 }

 private static String device(String name){
  if("laptop".equals(name))return "Laptop";
  if("phone".equals(name))return "Phone";
  return "";
 }

 String direction(){
  if("conflict".equals(kind)||"conflict".equals(action))return "Compare Phone and Laptop";
  if(!source.isEmpty()&&!destination.isEmpty()&&!source.equals(destination)){
   if("quarantine".equals(action))return "Remove on "+destination+" · change from "+source;
   if("mkdir".equals(action))return "Create folder on "+destination+" · from "+source;
   if("put".equals(action))return "Copy from "+source+" to "+destination;
  }
  return "Direction unavailable";
 }

 String reason(){
  switch(kind){
   case "excluded_child":return "Folder still contains a file excluded from sync.";
   case "directory":return "The folder still contains files.";
   case "conflict":return "Both devices changed this path, or the file types disagree.";
   case "approval":return "Removal is waiting for approval.";
   case "oversized":return "This file exceeds the automatic transfer size limit.";
   case "relay_oversized":return "This file exceeds the VPS relay limit.";
   case "permission":return "A device could not access the path.";
   case "space":return "A device reported that storage is full.";
   case "changing":return "File changed during a sync attempt.";
   default:return "The engine needs to recheck this path.";
  }
 }

 String nextStep(){
  if(paused)return "Resume this folder to let sync continue.";
  switch(kind){
   case "excluded_child":case "directory":
    return destination.isEmpty()?"Check both devices for remaining files before removing the folder."
     :"Check the folder on "+destination+". Keep a copy of any remaining files you want.";
   case "conflict":return "Compare the copies and save the version you want before replacing either.";
   case "approval":return "Review the proposed removal in the private dashboard.";
   case "oversized":case "relay_oversized":
    if(!excluded&&"oversized".equals(kind))return "Check available transfer capacity before copying this file.";
    return source.isEmpty()?"Check which device has the file, then copy it manually if needed."
     :"Copy manually from "+source+" to "+destination+" if you want the file on both devices.";
   case "permission":return "Check access to the path on the device that reported the error.";
   case "space":return "Check free storage before trying a manual copy.";
   case "changing":return "Let the file finish changing. Sync will retry.";
   default:return "Sync will retry automatically.";
  }
 }
}
