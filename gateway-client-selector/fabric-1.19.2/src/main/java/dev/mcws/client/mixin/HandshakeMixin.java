package dev.mcws.client.mixin;

import dev.mcws.client.ClientBridge;
import dev.mcws.client.SelectorSession;
import io.netty.buffer.Unpooled;
import net.minecraft.client.multiplayer.ClientHandshakePacketListenerImpl;
import net.minecraft.network.Connection;
import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.network.protocol.login.ClientboundCustomQueryPacket;
import net.minecraft.network.protocol.login.ServerboundCustomQueryPacket;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(value=ClientHandshakePacketListenerImpl.class,priority=2000)
public abstract class HandshakeMixin {
    @Shadow @Final private Connection connection;
    @Inject(method="handleCustomQuery",at=@At("HEAD"),cancellable=true)
    private void mcws$query(ClientboundCustomQueryPacket packet,CallbackInfo callback) {
        if (!packet.getIdentifier().toString().equals("mcws:select")) return;
        FriendlyByteBuf input=packet.getData();int length=input.readableBytes();
        if (length<=0 || length>SelectorSession.MAX_BYTES) {
            input.release();connection.disconnect(Component.literal("存档选择协议数据过大，请更新客户端组件。"));callback.cancel();return;
        }
        byte[] data=new byte[length];input.getBytes(input.readerIndex(),data);input.release();
        ClientBridge.receive(connection,data,answer->connection.send(new ServerboundCustomQueryPacket(packet.getTransactionId(),new FriendlyByteBuf(Unpooled.wrappedBuffer(answer)))));
        callback.cancel();
    }
}
