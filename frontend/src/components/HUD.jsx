import { useState, useRef, useEffect } from 'react';
import { useAssistantStore } from '../state/useAssistantStore';
import { Wifi, WifiOff, Activity, Terminal, Settings, Mic, Send } from 'lucide-react';
import { sendWebSocketEvent } from '../websocket/client';
import './HUD.css';

export default function HUD() {
  const { 
    assistantState, 
    amplitude, 
    currentAction, 
    currentCommand, 
    connectionStatus, 
    setAssistantState, 
    setAmplitude, 
    setCurrentCommand, 
    setCurrentAction 
  } = useAssistantStore();
  const [showDebug, setShowDebug] = useState(false);
  const [textCommand, setTextCommand] = useState('');
  const inputRef = useRef(null);

  useEffect(() => {
    const handleKeyDown = (e) => {
      // Focus if '/' is pressed and user is not already typing in an input/textarea
      if (e.key === '/' && document.activeElement.tagName !== 'INPUT' && document.activeElement.tagName !== 'TEXTAREA') {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  const handleTextSubmit = (e) => {
    if (e) e.preventDefault();
    if (!textCommand.trim()) return;
    
    sendWebSocketEvent('INJECT_TEXT', { text: textCommand.trim() });
    setTextCommand('');
  };

  const getStatusColor = () => {
    switch (assistantState) {
      case 'LISTENING': return '#00ffcc';
      case 'THINKING': return '#bb00ff';
      case 'EXECUTING': return '#ff5500';
      case 'SPEAKING': return '#00aaff';
      case 'IDLE':
      default: return '#0088cc';
    }
  };

  return (
    <div className="hud-container">
      {/* Top Bar */}
      <div className="hud-header">
        <div className="hud-title">
          <Activity className="hud-logo-icon" style={{ color: getStatusColor() }} />
          <span>BUDDY // CORE_VISUALIZER</span>
        </div>
        
        <div className="header-actions">
          <button 
            className={`mic-trigger-btn ${assistantState === 'LISTENING' ? 'active' : ''}`} 
            onClick={() => sendWebSocketEvent('LISTEN')}
            disabled={connectionStatus !== 'CONNECTED' || assistantState === 'LISTENING'}
            title="Trigger microphone recording manually"
          >
            <Mic className="mic-icon" />
            <span>{assistantState === 'LISTENING' ? 'LISTENING...' : 'TALK'}</span>
          </button>

          <button className={`debug-toggle ${showDebug ? 'active' : ''}`} onClick={() => setShowDebug(!showDebug)}>
            <Settings className="settings-icon" />
            <span>CONSOLE</span>
          </button>
          
          <div className={`connection-badge ${connectionStatus.toLowerCase()}`}>
            {connectionStatus === 'CONNECTED' ? (
              <Wifi className="conn-icon" />
            ) : (
              <WifiOff className="conn-icon" />
            )}
            <span>{connectionStatus}</span>
          </div>
        </div>
      </div>

      {/* Main Status Display (Center Bottom) */}
      <div className="hud-footer">
        <div className="status-glass">
          <div className="status-badge" style={{ borderColor: getStatusColor(), color: getStatusColor() }}>
            <span className="pulse-dot" style={{ backgroundColor: getStatusColor() }}></span>
            {assistantState}
          </div>
          
          {currentCommand ? (
            <div className="command-display">
              <span className="command-prompt">&gt; </span>
              <span className="command-text">{currentCommand}</span>
            </div>
          ) : (
            <div className="command-display empty">
              <span className="blink-cursor">_</span>
            </div>
          )}

          {assistantState === 'EXECUTING' && currentAction && (
            <div className="action-display">
              <Terminal className="action-icon" />
              <span>executing action: <strong>{currentAction}</strong></span>
            </div>
          )}
          
          {(assistantState === 'LISTENING' || assistantState === 'SPEAKING') && (
            <div className="amplitude-bar-container">
              <div className="amplitude-bar" style={{ width: `${amplitude * 100}%`, backgroundColor: getStatusColor() }}></div>
            </div>
          )}

          <form className="hud-command-input-container" onSubmit={handleTextSubmit}>
            <span className="hud-command-prompt">&gt;</span>
            <input
              ref={inputRef}
              type="text"
              className="hud-command-input"
              placeholder="Type command or press '/' to write..."
              value={textCommand}
              onChange={(e) => setTextCommand(e.target.value)}
              disabled={connectionStatus !== 'CONNECTED'}
            />
            <button 
              type="submit" 
              className="hud-command-send-btn" 
              disabled={connectionStatus !== 'CONNECTED' || !textCommand.trim()}
              title="Submit command to Buddy"
            >
              <Send size={14} />
            </button>
          </form>
        </div>
      </div>

      {/* Sci-Fi Debug Panel (Left Side) */}
      {showDebug && (
        <div className="debug-panel glass">
          <div className="debug-header">
            <h3>SIMULATOR_OVERRIDE</h3>
          </div>
          
          <div className="debug-row">
            <span>State Override:</span>
            <div className="override-grid">
              <button className={assistantState === 'IDLE' ? 'active' : ''} onClick={() => setAssistantState('IDLE')}>IDLE</button>
              <button className={assistantState === 'LISTENING' ? 'active' : ''} onClick={() => { setAssistantState('LISTENING'); setCurrentCommand('Listening for command...'); }}>LISTEN</button>
              <button className={assistantState === 'THINKING' ? 'active' : ''} onClick={() => { setAssistantState('THINKING'); setCurrentCommand('Thinking (Gemini Planner)...'); }}>THINK</button>
              <button className={assistantState === 'EXECUTING' ? 'active' : ''} onClick={() => { setAssistantState('EXECUTING'); setCurrentCommand('Open Google Chrome'); setCurrentAction('open_chrome'); }}>EXEC</button>
              <button className={assistantState === 'SPEAKING' ? 'active' : ''} onClick={() => { setAssistantState('SPEAKING'); setCurrentCommand('Buddy is speaking...'); }}>SPEAK</button>
            </div>
          </div>

          <div className="debug-row">
            <span>Audio Amplitude: {(amplitude).toFixed(2)}</span>
            <input 
              type="range" 
              min="0" 
              max="100" 
              value={amplitude * 100} 
              onChange={(e) => setAmplitude(parseFloat(e.target.value) / 100)} 
              disabled={assistantState !== 'LISTENING' && assistantState !== 'SPEAKING'}
            />
          </div>

          <div className="debug-row">
            <span>Current Command:</span>
            <div className="debug-input-group">
              <input 
                type="text" 
                value={currentCommand} 
                onChange={(e) => setCurrentCommand(e.target.value)} 
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    sendWebSocketEvent('INJECT_TEXT', { text: currentCommand });
                  }
                }}
                placeholder="Inject command text..."
              />
              <button 
                className="debug-send-btn" 
                onClick={() => sendWebSocketEvent('INJECT_TEXT', { text: currentCommand })}
              >
                Send
              </button>
            </div>
          </div>

          <div className="debug-row">
            <span>Current Action:</span>
            <input 
              type="text" 
              value={currentAction} 
              onChange={(e) => setCurrentAction(e.target.value)} 
              placeholder="Inject action..."
            />
          </div>
          
          <div className="system-metrics">
            <div>CORE_FREQ: 60FPS</div>
            <div>SHADERS: COMPILED</div>
            <div>RENDERER: WEBGL_2</div>
          </div>
        </div>
      )}
    </div>
  );
}
