package dev.ziwen.mcws.client;

import cpw.mods.fml.common.Mod;
import cpw.mods.fml.common.FMLCommonHandler;
import cpw.mods.fml.common.event.FMLInitializationEvent;
import cpw.mods.fml.common.eventhandler.SubscribeEvent;
import cpw.mods.fml.common.gameevent.TickEvent;

@Mod(modid="mcws_client_selector",name="Minecraft World Selector",version="1.1.0",acceptableRemoteVersions="*")
public final class ClientMod {
    @Mod.EventHandler public void init(FMLInitializationEvent event){if(FMLCommonHandler.instance().getSide().isClient())FMLCommonHandler.instance().bus().register(this);}
    @SubscribeEvent public void tick(TickEvent.ClientTickEvent event){if(event.phase==TickEvent.Phase.END)LegacyBootstrap.tick();}
}
