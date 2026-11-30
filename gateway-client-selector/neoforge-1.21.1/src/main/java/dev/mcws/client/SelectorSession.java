package dev.mcws.client;

import com.google.gson.*;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import java.io.IOException;
import java.io.StringReader;
import java.math.BigDecimal;
import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.function.Consumer;

/** Login-only protocol state. It never reads player credentials or world data. */
public final class SelectorSession {
    public static final int MAX_BYTES = 16384;
    public interface Ui {
        void changed(boolean layout);
        void ready();
        void disconnect(String reason);
    }
    public record World(String id, String name, boolean available) {}
    private record Pending(int sequence, Consumer<byte[]> reply) {}
    private final Ui ui;
    private final Map<Integer,List<World>> catalog = new TreeMap<>();
    private final Map<Integer,Consumer<byte[]>> catalogReplies = new TreeMap<>();
    private String nonce, chosen, selected;
    private String status = "正在读取存档列表…";
    private int pages = 0, page = 0, sequence = -1;
    private Pending heldWait;
    private boolean closed = false;

    public SelectorSession(Ui ui) { this.ui = Objects.requireNonNull(ui); }
    public String status() { return status; }
    public int page() { return page; }
    public int pages() { return pages; }
    public String chosen() { return chosen; }
    public boolean confirmed() { return selected != null; }
    public boolean closed() { return closed; }
    public boolean complete() { return pages > 0 && catalog.size() == pages; }
    public boolean hasPage(int value) { return catalog.containsKey(value); }
    public List<World> worlds() { return catalog.getOrDefault(page, List.of()); }
    public boolean canConfirm() {
        return !closed && selected == null && complete() && find(chosen).map(World::available).orElse(false);
    }
    private Optional<World> find(String id) {
        return catalog.values().stream().flatMap(Collection::stream).filter(w -> w.id().equals(id)).findFirst();
    }
    public void choose(String id) {
        if (!closed && selected == null && find(id).map(World::available).orElse(false)) {
            chosen = id; ui.changed(true);
        }
    }
    public void page(int value) {
        if (!closed && selected == null && catalog.containsKey(value)) { page = value; ui.changed(true); }
    }
    public void confirm() {
        if (!canConfirm()) return;
        selected = chosen; status = "正在准备所选存档，请稍候…";
        List<Consumer<byte[]>> replies = new ArrayList<>(catalogReplies.values());
        catalogReplies.clear();
        JsonObject answer = answer("select"); answer.addProperty("world_id", selected);
        for (Consumer<byte[]> reply : replies) send(reply, answer);
        ui.changed(true);
    }
    public void cancel() { close("已取消选择存档。"); }
    private void close(String message) {
        if (closed) return;
        closed = true;
        if (nonce != null) {
            JsonObject answer = answer("cancel");
            for (Consumer<byte[]> reply : catalogReplies.values()) send(reply, answer);
            if (heldWait != null) send(heldWait.reply(), answer);
        }
        catalogReplies.clear(); heldWait = null; ui.disconnect(message);
    }
    public void receive(byte[] data, Consumer<byte[]> reply) {
        if (closed) return;
        try {
            JsonObject message = decode(data);
            if (integer(message,"v",1,1) != 1) throw new IllegalArgumentException();
            String type = string(message,"type",16), token = string(message,"nonce",32);
            if (!token.matches("[a-f0-9]{32}") || nonce != null && !nonce.equals(token)) throw new IllegalArgumentException();
            if (nonce == null) {
                if (!type.equals("catalog")) throw new IllegalArgumentException();
                nonce = token;
            }
            switch (type) {
                case "catalog" -> receiveCatalog(message, reply);
                case "wait" -> receiveWait(message, reply);
                case "ready" -> receiveReady(message, reply);
                default -> throw new IllegalArgumentException();
            }
        } catch (RuntimeException | IOException error) {
            close("存档选择协议无效，请更新客户端组件后重试。");
        }
    }
    private void receiveCatalog(JsonObject message, Consumer<byte[]> reply) {
        fields(message,"v","type","nonce","page","pages","worlds");
        int count = integer(message,"pages",1,16), index = integer(message,"page",0,count-1);
        if (selected != null || pages != 0 && pages != count || catalog.containsKey(index)) throw new IllegalArgumentException();
        JsonElement raw = message.get("worlds");
        if (raw == null || !raw.isJsonArray() || raw.getAsJsonArray().size() > 16) throw new IllegalArgumentException();
        Set<String> ids = new HashSet<>();
        catalog.values().forEach(values -> values.forEach(world -> ids.add(world.id())));
        List<World> worlds = new ArrayList<>();
        for (JsonElement value : raw.getAsJsonArray()) {
            if (!value.isJsonObject()) throw new IllegalArgumentException();
            JsonObject item = value.getAsJsonObject(); fields(item,"id","name","available");
            String id = string(item,"id",7), name = string(item,"name",160);
            JsonElement available = item.get("available");
            if (!id.matches("[1-9][0-9]{0,6}") || !ids.add(id) || available == null || !available.isJsonPrimitive() || !available.getAsJsonPrimitive().isBoolean()) throw new IllegalArgumentException();
            if (name.codePoints().anyMatch(Character::isISOControl)) throw new IllegalArgumentException();
            worlds.add(new World(id,name,available.getAsBoolean()));
        }
        pages = count; catalog.put(index,List.copyOf(worlds)); catalogReplies.put(index,reply);
        status = complete() ? "正版身份已验证。请选择存档后进入。" : "正在读取完整存档列表…";
        ui.changed(true);
    }
    private void receiveWait(JsonObject message, Consumer<byte[]> reply) {
        fields(message,"v","type","nonce","message","sequence");
        int next = integer(message,"sequence",0,Integer.MAX_VALUE);
        if (next <= sequence) throw new IllegalArgumentException();
        String text = string(message,"message",512);
        if (text.codePoints().anyMatch(Character::isISOControl)) throw new IllegalArgumentException();
        if (heldWait != null) ack(heldWait);
        sequence = next; heldWait = new Pending(next,reply); status = text;
        // Keep the current query outstanding until the next query, including
        // chooser keepalives. Velocity must never finish login prematurely.
        ui.changed(false);
    }
    private void receiveReady(JsonObject message, Consumer<byte[]> reply) {
        fields(message,"v","type","nonce");
        if (selected == null) throw new IllegalArgumentException();
        if (heldWait != null) ack(heldWait);
        heldWait = null; send(reply,answer("ack")); closed = true; ui.ready();
    }
    private void ack(Pending pending) {
        JsonObject answer = answer("ack"); answer.addProperty("sequence",pending.sequence()); send(pending.reply(),answer);
    }
    private JsonObject answer(String type) {
        JsonObject result = new JsonObject(); result.addProperty("v",1); result.addProperty("type",type); result.addProperty("nonce",nonce); return result;
    }
    private static void send(Consumer<byte[]> reply, JsonObject value) {
        try { reply.accept(value.toString().getBytes(StandardCharsets.UTF_8)); } catch (RuntimeException ignored) { }
    }
    private static void fields(JsonObject value, String... names) {
        if (!value.keySet().equals(Set.of(names))) throw new IllegalArgumentException();
    }
    private static String string(JsonObject value, String key, int maximum) {
        JsonElement item = value.get(key);
        if (item == null || !item.isJsonPrimitive() || !item.getAsJsonPrimitive().isString()) throw new IllegalArgumentException();
        String result = item.getAsString();
        if (result.length() > maximum) throw new IllegalArgumentException();
        return result;
    }
    private static int integer(JsonObject value, String key, int minimum, int maximum) {
        JsonElement item = value.get(key);
        if (item == null || !item.isJsonPrimitive() || !item.getAsJsonPrimitive().isNumber() || !item.getAsString().matches("[0-9]{1,10}")) throw new IllegalArgumentException();
        long result = Long.parseLong(item.getAsString());
        if (result < minimum || result > maximum) throw new IllegalArgumentException();
        return (int)result;
    }
    private static JsonObject decode(byte[] data) throws IOException {
        if (data == null || data.length == 0 || data.length > MAX_BYTES) throw new IllegalArgumentException();
        String text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(data)).toString();
        try (JsonReader reader = new JsonReader(new StringReader(text))) {
            reader.setLenient(false); JsonElement value = read(reader,0);
            if (!value.isJsonObject() || reader.peek() != JsonToken.END_DOCUMENT) throw new IllegalArgumentException();
            return value.getAsJsonObject();
        }
    }
    private static JsonElement read(JsonReader reader, int depth) throws IOException {
        if (depth > 4) throw new IllegalArgumentException();
        return switch (reader.peek()) {
            case BEGIN_OBJECT -> {
                JsonObject value = new JsonObject(); reader.beginObject();
                while (reader.hasNext()) {
                    String name = reader.nextName();
                    if (name.length() > 32 || value.has(name) || value.size() >= 16) throw new IllegalArgumentException();
                    value.add(name,read(reader,depth+1));
                }
                reader.endObject(); yield value;
            }
            case BEGIN_ARRAY -> {
                JsonArray value = new JsonArray(); reader.beginArray();
                while (reader.hasNext()) { if (value.size() >= 16) throw new IllegalArgumentException(); value.add(read(reader,depth+1)); }
                reader.endArray(); yield value;
            }
            case STRING -> { String value=reader.nextString(); if (value.length()>512) throw new IllegalArgumentException(); yield new JsonPrimitive(value); }
            case NUMBER -> { String value=reader.nextString(); if (value.length()>32) throw new IllegalArgumentException(); yield new JsonPrimitive(new BigDecimal(value)); }
            case BOOLEAN -> new JsonPrimitive(reader.nextBoolean());
            default -> throw new IllegalArgumentException();
        };
    }
}
