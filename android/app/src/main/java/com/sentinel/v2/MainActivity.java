package com.sentinel.v2;

import android.os.Bundle;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(SentinelPhonePlugin.class);
        super.onCreate(savedInstanceState);
        // Let the call's video start on its own. Without this the WebView waits for a tap and shows a play button.
        getBridge().getWebView().getSettings().setMediaPlaybackRequiresUserGesture(false);
    }
}
