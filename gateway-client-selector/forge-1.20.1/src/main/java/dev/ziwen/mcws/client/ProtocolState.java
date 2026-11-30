package dev.ziwen.mcws.client;

import com.google.gson.*;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import java.io.StringReader;
import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.*;

/** Per-connection, bounded login negotiation. It contains no Minecraft credentials. */
public final class ProtocolState {
    public interface Reply { void send(byte[] response); }
    public interface Host { void execute(Runnable action); void changed(ProtocolState state); void ready(); void close(String reason); }
    public static final class World {
        public final String id, name; public final boolean available;
        World(String id,String name,boolean available){this.id=id;this.name=name;this.available=available;}
    }
    private static final Gson JSON=new Gson();
    private final Host host;
    private final TreeMap<Integer,List<World>> pages=new TreeMap<Integer,List<World>>();
    private final List<Reply> catalogs=new ArrayList<Reply>(), waits=new ArrayList<Reply>();
    private String nonce, selected;
    private int pageCount, revision;
    private long sequence=-1;
    private boolean ended;
    private String status="正在读取存档列表…";

    public ProtocolState(Host host){this.host=host;}
    public String status(){return status;}
    public boolean chosen(){return selected!=null;}
    public boolean ended(){return ended;}
    public int revision(){return revision;}
    public boolean complete(){return pageCount>0&&pages.size()==pageCount;}
    public List<World> worlds(){List<World> result=new ArrayList<World>();for(List<World> page:pages.values())result.addAll(page);return result;}

    public void receive(byte[] bytes,Reply reply){
        try {
            if(bytes==null||bytes.length==0||bytes.length>16384)throw new IllegalArgumentException();
            String text=StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
            JsonReader reader=new JsonReader(new StringReader(text));reader.setLenient(false);
            final JsonElement value=read(reader,0,new int[]{0});
            if(reader.peek()!=JsonToken.END_DOCUMENT||!value.isJsonObject())throw new IllegalArgumentException();
            final JsonObject message=value.getAsJsonObject();
            host.execute(new Runnable(){public void run(){try{apply(message,reply);}catch(Exception error){fail();}}});
        } catch(Exception error){host.execute(new Runnable(){public void run(){fail();}});}
    }

    private static JsonElement read(JsonReader reader,int depth,int[] count)throws Exception {
        if(depth>8||++count[0]>2048)throw new IllegalArgumentException();
        switch(reader.peek()){
            case BEGIN_OBJECT:
                JsonObject object=new JsonObject();Set<String> keys=new HashSet<String>();reader.beginObject();
                while(reader.hasNext()){String key=reader.nextName();if(key.length()>64||!keys.add(key))throw new IllegalArgumentException();object.add(key,read(reader,depth+1,count));}
                reader.endObject();return object;
            case BEGIN_ARRAY:
                JsonArray array=new JsonArray();reader.beginArray();while(reader.hasNext()){if(array.size()>=64)throw new IllegalArgumentException();array.add(read(reader,depth+1,count));}reader.endArray();return array;
            case STRING:
                String string=reader.nextString();if(string.length()>512)throw new IllegalArgumentException();return new JsonPrimitive(string);
            case NUMBER:
                String number=reader.nextString();if(!number.matches("-?[0-9]{1,15}"))throw new IllegalArgumentException();return new JsonPrimitive(Long.valueOf(number));
            case BOOLEAN:return new JsonPrimitive(reader.nextBoolean());
            case NULL:reader.nextNull();return JsonNull.INSTANCE;
            default:throw new IllegalArgumentException();
        }
    }
    private static String text(JsonObject message,String key,int maximum){
        JsonElement value=message.get(key);if(value==null||!value.isJsonPrimitive()||!value.getAsJsonPrimitive().isString())throw new IllegalArgumentException();
        String result=value.getAsString();if(result.length()>maximum)throw new IllegalArgumentException();return result;
    }
    private static long integer(JsonObject message,String key,long maximum){
        JsonElement value=message.get(key);if(value==null||!value.isJsonPrimitive()||!value.getAsJsonPrimitive().isNumber())throw new IllegalArgumentException();
        long result=value.getAsLong();if(result<0||result>maximum)throw new IllegalArgumentException();return result;
    }
    private static String clean(String value){return value.replaceAll("[\\x00-\\x1f\\x7f§]","");}
    private JsonObject response(String type){JsonObject value=new JsonObject();value.addProperty("v",1);value.addProperty("type",type);value.addProperty("nonce",nonce);return value;}
    private static void send(Reply reply,JsonObject value){reply.send(JSON.toJson(value).getBytes(StandardCharsets.UTF_8));}
    private void acknowledgeWait(){if(waits.isEmpty())return;JsonObject ack=response("ack");ack.addProperty("sequence",sequence);for(Reply reply:waits)send(reply,ack);waits.clear();}

    private void apply(JsonObject message,Reply reply){
        if(integer(message,"v",1)!=1)throw new IllegalArgumentException();
        String type=text(message,"type",16), incoming=text(message,"nonce",32);
        if(!incoming.matches("[a-f0-9]{32}"))throw new IllegalArgumentException();
        if(nonce==null)nonce=incoming;else if(!nonce.equals(incoming))throw new IllegalArgumentException();
        if(ended){send(reply,response("cancel"));return;}
        if("catalog".equals(type)){
            int count=(int)integer(message,"pages",32), page=(int)integer(message,"page",31);
            if(count<1||page>=count||(pageCount!=0&&pageCount!=count))throw new IllegalArgumentException();
            JsonElement raw=message.get("worlds");if(raw==null||!raw.isJsonArray()||raw.getAsJsonArray().size()>16)throw new IllegalArgumentException();
            List<World> worlds=new ArrayList<World>();Set<String> ids=new HashSet<String>();
            for(JsonElement item:raw.getAsJsonArray()){
                if(!item.isJsonObject())throw new IllegalArgumentException();JsonObject row=item.getAsJsonObject();
                String id=text(row,"id",7), name=clean(text(row,"name",160));JsonElement available=row.get("available");
                if(!id.matches("[1-9][0-9]{0,6}")||!ids.add(id)||available==null||!available.isJsonPrimitive()||!available.getAsJsonPrimitive().isBoolean())throw new IllegalArgumentException();
                worlds.add(new World(id,name,available.getAsBoolean()));
            }
            if(pages.containsKey(page)){
                List<World> old=pages.get(page);if(old.size()!=worlds.size())throw new IllegalArgumentException();
                for(int i=0;i<old.size();i++)if(!old.get(i).id.equals(worlds.get(i).id)||!old.get(i).name.equals(worlds.get(i).name)||old.get(i).available!=worlds.get(i).available)throw new IllegalArgumentException();
            }else{
                for(World world:worlds)for(World old:worlds())if(old.id.equals(world.id))throw new IllegalArgumentException();
                pageCount=count;pages.put(page,worlds);revision++;
            }
            if(selected!=null){JsonObject answer=response("select");answer.addProperty("world_id",selected);send(reply,answer);}
            else{if(catalogs.size()>=64)throw new IllegalArgumentException();catalogs.add(reply);status=complete()?"请选择需要进入的存档，再点击进入存档。":"正在读取其余存档列表…";}
        }else if("wait".equals(type)){
            long next=integer(message,"sequence",Integer.MAX_VALUE);String messageText=clean(text(message,"message",300));
            if(next<sequence){JsonObject ack=response("ack");ack.addProperty("sequence",next);send(reply,ack);return;}
            if(next>sequence){acknowledgeWait();sequence=next;}
            if(waits.size()>=64)throw new IllegalArgumentException();waits.add(reply);
            status=messageText.isEmpty()?(selected==null?"请选择需要进入的存档。":"正在启动所选存档，请稍候…"):messageText;
        }else if("ready".equals(type)){
            if(selected==null)throw new IllegalArgumentException();acknowledgeWait();send(reply,response("ack"));ended=true;host.ready();return;
        }else throw new IllegalArgumentException();
        host.changed(this);
    }
    public void choose(String id){
        if(ended||selected!=null||!complete())return;
        boolean allowed=false;for(World world:worlds())if(world.id.equals(id)&&world.available)allowed=true;
        if(!allowed)return;selected=id;revision++;status="正在启动并连接所选存档，请稍候…";
        try{JsonObject answer=response("select");answer.addProperty("world_id",id);for(Reply reply:catalogs)send(reply,answer);catalogs.clear();host.changed(this);}catch(RuntimeException error){fail();}
    }
    public void cancel(){if(ended)return;ended=true;try{if(nonce!=null){JsonObject message=response("cancel");for(Reply reply:catalogs)send(reply,message);for(Reply reply:waits)send(reply,message);}}catch(RuntimeException ignored){}finally{catalogs.clear();waits.clear();host.close("已取消进入存档。");}}
    private void fail(){if(ended)return;ended=true;catalogs.clear();waits.clear();host.close("存档入口响应无效。请联系管理员。");}
}
