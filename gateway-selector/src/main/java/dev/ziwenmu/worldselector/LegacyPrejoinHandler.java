package dev.ziwenmu.worldselector;

import com.velocitypowered.proxy.protocol.packet.PluginMessagePacket;
import io.netty.buffer.ByteBufUtil;
import io.netty.channel.ChannelHandlerContext;
import io.netty.channel.ChannelInboundHandlerAdapter;
import io.netty.util.ReferenceCountUtil;
import java.util.function.Consumer;

/** Pinned Velocity adapter: claim only our channel before the initial backend. */
final class LegacyPrejoinHandler extends ChannelInboundHandlerAdapter {
    private final Consumer<byte[]> response;
    private final Runnable disconnected;

    LegacyPrejoinHandler(Consumer<byte[]> response, Runnable disconnected) {
        this.response = response; this.disconnected = disconnected;
    }

    @Override public void channelRead(ChannelHandlerContext context, Object message) throws Exception {
        if (message instanceof PluginMessagePacket packet && PrejoinProtocol.CHANNEL.equals(packet.getChannel())) {
            try {
                int size = packet.content().readableBytes();
                response.accept(size > 0 && size <= PrejoinProtocol.MAX_PAYLOAD
                        ? ByteBufUtil.getBytes(packet.content()) : null);
            } finally {
                ReferenceCountUtil.release(message);
            }
        } else {
            context.fireChannelRead(message);
        }
    }

    @Override public void channelInactive(ChannelHandlerContext context) throws Exception {
        disconnected.run(); context.fireChannelInactive();
    }
}
