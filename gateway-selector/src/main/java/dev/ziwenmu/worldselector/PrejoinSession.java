package dev.ziwenmu.worldselector;

import com.google.gson.JsonObject;
import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.LongSupplier;

/** One premium-authenticated connection's selection; no backend fallback. */
final class PrejoinSession implements AutoCloseable {
    interface Wire extends AutoCloseable {
        boolean modern();
        void send(byte[] message, Consumer<byte[]> reply);
        void close();
    }
    record Ensure(boolean ready, String serverName) { }
    interface Controller {
        CompletionStage<Ensure> ensure(String worldId);
        CompletionStage<Boolean> authorize(String serverName);
    }
    static final String UPDATE_CLIENT = "请下载并使用更新后的 CurseForge 客户端（缺少连接前选档组件）";
    static final String CONTROLLER_UNAVAILABLE = "存档控制服务暂时不可用，请稍后重连或联系管理员。";
    private static final class SelectionFailure extends IllegalStateException {
        private final String userMessage;
        SelectionFailure(String message) { super(message); userMessage=message; }
    }

    /** Only our typed, bounded failures may cross the asynchronous login boundary. */
    static String failureMessage(Throwable error, String fallback) {
        Throwable current=error;
        for (int depth=0; current!=null && depth<12; depth++) {
            if (current instanceof SelectionFailure failure) return failure.userMessage;
            if (current instanceof ControllerFailure failure) return failure.userMessage();
            if (!(current instanceof java.util.concurrent.CompletionException) &&
                !(current instanceof java.util.concurrent.ExecutionException)) break;
            current=current.getCause();
        }
        return fallback;
    }
    private enum Phase { NEW, SELECTING, STARTING, READY, CLOSED }
    private final String nonce;
    private final List<PrejoinProtocol.World> worlds;
    private final Set<String> available = new HashSet<>();
    private final Wire wire;
    private final Controller controller;
    private final ScheduledExecutorService scheduler;
    private final BooleanSupplier active;
    private final LongSupplier clock;
    private final Consumer<String> failure;
    private final CompletableFuture<String> selected = new CompletableFuture<>();
    private final Set<Integer> sentWaits = new HashSet<>();
    private Phase phase = Phase.NEW;
    private String chosen;
    private boolean componentSeen;
    private boolean readyAccepted;
    private int sequence, outstanding;
    private long started, deadline;
    private ScheduledFuture<?> heartbeat, polling;

    PrejoinSession(String nonce, List<PrejoinProtocol.World> worlds, Wire wire, Controller controller,
                   ScheduledExecutorService scheduler, BooleanSupplier active, LongSupplier clock, Consumer<String> failure) {
        PrejoinProtocol.envelope("catalog", nonce);
        this.nonce = nonce; this.worlds = List.copyOf(worlds); this.wire = wire; this.controller = controller;
        this.scheduler = scheduler; this.active = active; this.clock = clock; this.failure = failure;
        for (PrejoinProtocol.World world : worlds) if (world.available()) available.add(world.id());
    }

    CompletableFuture<String> selection() { return selected; }
    synchronized boolean pending() { return phase != Phase.CLOSED && !selected.isDone(); }
    synchronized String nonce() { return nonce; }

    synchronized void start() {
        if (phase != Phase.NEW) return;
        if (available.isEmpty()) { fail("没有可进入的存档，请联系管理员检查"); return; }
        phase = Phase.SELECTING; started = clock.getAsLong(); deadline = started + Duration.ofSeconds(120).toNanos();
        try {
            for (JsonObject page : PrejoinProtocol.catalog(nonce, worlds)) send(page, "catalog", -1);
            waitMessage();
            heartbeat = scheduler.scheduleAtFixedRate(this::tick, 3, 3, TimeUnit.SECONDS);
        } catch (RuntimeException unavailable) { fail("连接前选档组件暂不可用，请重新连接"); }
    }

    synchronized void tick() {
        if (phase == Phase.NEW || phase == Phase.CLOSED) return;
        if (!active.getAsBoolean()) { close(); return; }
        long now = clock.getAsLong();
        if (!componentSeen && now - started >= Duration.ofSeconds(12).toNanos()) { fail(UPDATE_CLIENT); return; }
        if (now >= deadline) { fail(phase == Phase.SELECTING ? "选档已超时，请重新连接后选择存档" : "存档启动超时，请稍后重新连接"); return; }
        if (phase == Phase.SELECTING || phase == Phase.STARTING) waitMessage();
    }

    private void waitMessage() {
        if (phase != Phase.SELECTING && phase != Phase.STARTING) return;
        int next = ++sequence; sentWaits.add(next);
        if (sentWaits.size() > 32) { fail("选档组件响应异常，请更新客户端后重新连接"); return; }
        String message = phase == Phase.SELECTING ? "请选择需要进入的存档" : "正在启动所选存档，请稍候…";
        send(PrejoinProtocol.waitMessage(nonce, message, next), "wait", next);
    }

    private void send(JsonObject message, String kind, int expectedSequence) {
        if (phase == Phase.CLOSED) return;
        try {
            if (wire.modern() && ++outstanding > 32) { fail("选档组件未及时响应，请更新客户端后重新连接"); return; }
            wire.send(PrejoinProtocol.encode(message), raw -> modernReply(raw, kind, expectedSequence));
        } catch (RuntimeException unavailable) { fail("选档连接已中断，请重新连接"); }
    }

    private synchronized void modernReply(byte[] raw, String kind, int expectedSequence) {
        if (wire.modern()) outstanding--;
        if (phase == Phase.CLOSED) return;
        if (raw == null) { fail(UPDATE_CLIENT); return; }
        try {
            JsonObject reply = PrejoinProtocol.reply(raw, nonce);
            String type = reply.get("type").getAsString();
            if (type.equals("cancel")) { fail("已取消选档"); return; }
            if (kind.equals("catalog") && type.equals("select")) select(reply.get("world_id").getAsString());
            else if (kind.equals("wait") && type.equals("ack") && reply.has("sequence") && reply.get("sequence").getAsInt() == expectedSequence) acknowledge(expectedSequence);
            else if (kind.equals("ready") && type.equals("ack") && !reply.has("sequence")) readyAcknowledged();
            else throw new IllegalArgumentException();
        } catch (RuntimeException malformed) { fail("选档组件响应无效，请更新客户端后重新连接"); }
        finally {finishReadyIfDrained();}
    }

    synchronized void legacyReply(byte[] raw) {
        if (phase == Phase.CLOSED) return;
        try {
            JsonObject reply = PrejoinProtocol.reply(raw, nonce);
            switch (reply.get("type").getAsString()) {
                case "cancel" -> fail("已取消选档");
                case "select" -> select(reply.get("world_id").getAsString());
                case "ack" -> { if (reply.has("sequence")) acknowledge(reply.get("sequence").getAsInt()); else readyAcknowledged(); }
                default -> throw new IllegalArgumentException();
            }
        } catch (RuntimeException malformed) { fail("选档组件响应无效，请更新客户端后重新连接"); }
    }

    private void acknowledge(int value) {
        if (!sentWaits.remove(value)) throw new IllegalArgumentException();
        componentSeen = true;
    }

    private void select(String world) {
        if (phase == Phase.STARTING || phase == Phase.READY) {
            if (!world.equals(chosen)) throw new IllegalArgumentException();
            return;
        }
        if (phase != Phase.SELECTING || !available.contains(world)) throw new IllegalArgumentException();
        componentSeen = true; chosen = world; phase = Phase.STARTING;
        deadline = clock.getAsLong() + Duration.ofSeconds(600).toNanos();
        // Add the warmup anchor before this catalog response callback returns.
        // The client ACKs an older wait only when the next wait arrives.
        waitMessage();
        ensure();
    }

    private void ensure() {
        synchronized (this) { if (phase != Phase.STARTING || !active.getAsBoolean()) return; }
        try {
            controller.ensure(chosen).whenComplete((result, error) -> {
                synchronized (this) {
                    if (phase != Phase.STARTING) return;
                    if (error != null || result == null) { fail(failureMessage(error, "所选存档暂时无法启动，请稍后重连或联系管理员。")); return; }
                    if (!result.ready()) {
                        polling = scheduler.schedule(this::ensure, 2, TimeUnit.SECONDS); return;
                    }
                    if (!("world-" + chosen).equals(result.serverName())) { fail("存档目标校验失败，连接已停止"); return; }
                    try {
                        controller.authorize(result.serverName()).whenComplete((allowed, authorizationError) -> {
                            synchronized (this) {
                                if (phase != Phase.STARTING) return;
                                if (authorizationError != null || !Boolean.TRUE.equals(allowed)) { fail(failureMessage(authorizationError,"没有进入该存档的权限，请联系管理员。")); return; }
                                phase = Phase.READY;
                                send(PrejoinProtocol.envelope("ready", nonce), "ready", -1);
                            }
                        });
                    } catch (RuntimeException unavailable) { fail("存档权限验证暂不可用，请稍后重新连接"); }
                }
            });
        } catch (RuntimeException unavailable) { fail("所选存档暂时无法启动，请稍后重新连接"); }
    }

    private void readyAcknowledged() {
        if (phase != Phase.READY || chosen == null || !active.getAsBoolean()) throw new IllegalArgumentException();
        readyAccepted=true;finishReadyIfDrained();
    }

    private void finishReadyIfDrained() {
        if(phase==Phase.READY && readyAccepted && (!wire.modern() || outstanding==0)){
            if(!active.getAsBoolean()){close();return;}
            selected.complete("world-"+chosen);finish();
        }
    }

    synchronized void fail(String message) {
        if (phase == Phase.CLOSED) return;
        selected.completeExceptionally(new SelectionFailure(message)); finish(); failure.accept(message);
    }

    private void finish() {
        phase = Phase.CLOSED;
        if (heartbeat != null) heartbeat.cancel(false);
        if (polling != null) polling.cancel(false);
        wire.close(); sentWaits.clear();
    }

    @Override public synchronized void close() {
        if (phase != Phase.CLOSED) {
            selected.completeExceptionally(new IllegalStateException("选档连接已结束")); finish();
        }
    }
}
