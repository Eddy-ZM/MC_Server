package dev.ziwen.mcws.client;

import net.minecraftforge.api.distmarker.Dist;
import net.minecraftforge.fml.DistExecutor;
import net.minecraftforge.fml.common.Mod;

@Mod("mcws_client_selector")
public final class ClientMod {
    public ClientMod(){DistExecutor.safeRunWhenOn(Dist.CLIENT,()->ClientBootstrap::init);}
}
