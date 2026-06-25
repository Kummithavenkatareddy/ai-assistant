import { useState, useRef, useEffect } from 'react';
import { useAssistantStore } from '../state/useAssistantStore';
import { Wifi, WifiOff, Activity, Terminal, Settings, Mic, Send, Brain, Pin, Trash2, Edit3, Plus, CheckSquare, Square, Folder, Eye, Camera } from 'lucide-react';
import { sendWebSocketEvent } from '../websocket/client';
import './HUD.css';

export default function HUD() {
  const { 
    assistantState, 
    amplitude, 
    currentAction, 
    currentCommand, 
    connectionStatus, 
    chatHistory,
    setAssistantState, 
    setAmplitude, 
    setCurrentCommand, 
    setCurrentAction,
    addChatMessage,
    memories,
    sessionSummaries,
    activeProject,
    projects,
    projectTasks,
    visionActive,
    latestScreenshot,
    latestAnalysis,
    visionProvider
  } = useAssistantStore();

  const handleAccept = () => {
    if (connectionStatus === 'CONNECTED') {
      sendWebSocketEvent('SUGGESTION_ACCEPTED');
    } else {
      setAssistantState('CONVERSATION_MODE_ACTIVE');
      setCurrentCommand('Conversation Active... Say anything!');
      addChatMessage('system', 'User accepted the suggestion.');
      addChatMessage('buddy', "Okay, let's do that.");
    }
  };

  const handleDismiss = () => {
    if (connectionStatus === 'CONNECTED') {
      sendWebSocketEvent('SUGGESTION_DISMISSED');
    } else {
      setAssistantState('IDLE');
      setCurrentCommand('');
      addChatMessage('system', 'User dismissed the suggestion.');
    }
  };

  const [showDebug, setShowDebug] = useState(false);
  const [showMemory, setShowMemory] = useState(false);
  const [showVision, setShowVision] = useState(false);
  const [newMemoryText, setNewMemoryText] = useState('');
  const [editingMemoryId, setEditingMemoryId] = useState(null);
  const [editingText, setEditingText] = useState('');
  const [newProjTaskText, setNewProjTaskText] = useState('');

  const handleAddMemory = (e) => {
    if (e) e.preventDefault();
    if (!newMemoryText.trim()) return;
    sendWebSocketEvent('ADD_MEMORY', {
      content: newMemoryText.trim(),
      project_name: activeProject,
      importance: 5.0
    });
    setNewMemoryText('');
  };

  const handleTogglePin = (id, isPinned) => {
    sendWebSocketEvent('PIN_MEMORY', { id, is_pinned: !isPinned });
  };

  const handleDeleteMemory = (id) => {
    sendWebSocketEvent('DELETE_MEMORY', { id });
  };

  const handleStartEdit = (id, content) => {
    setEditingMemoryId(id);
    setEditingText(content);
  };

  const handleSaveEdit = (id) => {
    if (!editingText.trim()) return;
    sendWebSocketEvent('EDIT_MEMORY', { id, content: editingText.trim() });
    setEditingMemoryId(null);
    setEditingText('');
  };

  const handleAddProjectTask = (e) => {
    if (e) e.preventDefault();
    if (!newProjTaskText.trim()) return;
    sendWebSocketEvent('ADD_PROJECT_TASK', {
      project_name: activeProject,
      task_text: newProjTaskText.trim()
    });
    setNewProjTaskText('');
  };

  const handleToggleTask = (id) => {
    sendWebSocketEvent('TOGGLE_PROJECT_TASK', { id });
  };

  const handleDeleteTask = (id) => {
    sendWebSocketEvent('DELETE_PROJECT_TASK', { id });
  };

  const handleChangeProject = (projName) => {
    if (projName === '__new__') {
      const name = prompt("Enter new project name:");
      if (name && name.trim()) {
        sendWebSocketEvent('SET_ACTIVE_PROJECT', { name: name.trim() });
      }
    } else {
      sendWebSocketEvent('SET_ACTIVE_PROJECT', { name: projName });
    }
  };

  const [textCommand, setTextCommand] = useState('');
  const inputRef = useRef(null);
  const chatEndRef = useRef(null);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chatHistory]);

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
      case 'PROACTIVE_SUGGESTION': return '#bb00ff';
      case 'EXECUTING': return '#ff5500';
      case 'SPEAKING': return '#00aaff';
      case 'STARTUP_GREETING': return '#ff00bb';
      case 'CONVERSATION_MODE_STARTED': return '#ff0077';
      case 'CONVERSATION_MODE_ACTIVE': return '#ff0077';
      case 'CONVERSATION_MODE_ENDED': return '#0088cc';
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

          <button 
            className={`debug-toggle ${showMemory ? 'active' : ''}`} 
            onClick={() => {
              setShowMemory(!showMemory);
              if (showDebug) setShowDebug(false);
              if (showVision) setShowVision(false);
            }}
          >
            <Brain className="settings-icon" />
            <span>MEMORY</span>
          </button>

          <button 
            className={`debug-toggle ${showVision ? 'active' : ''}`} 
            onClick={() => {
              setShowVision(!showVision);
              if (showMemory) setShowMemory(false);
              if (showDebug) setShowDebug(false);
            }}
          >
            <Eye className="settings-icon" />
            <span>VISION</span>
          </button>

          <button 
            className={`debug-toggle ${showDebug ? 'active' : ''}`} 
            onClick={() => {
              setShowDebug(!showDebug);
              if (showMemory) setShowMemory(false);
              if (showVision) setShowVision(false);
            }}
          >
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
        <div className={`status-glass ${
          assistantState === 'CONVERSATION_MODE_ACTIVE' || 
          assistantState === 'CONVERSATION_MODE_STARTED' || 
          assistantState === 'STARTUP_GREETING' ||
          assistantState === 'PROACTIVE_SUGGESTION'
            ? 'conversation-active' : ''
        }`}>
          <div className="status-badge" style={{ borderColor: getStatusColor(), color: getStatusColor() }}>
            <span className="pulse-dot" style={{ backgroundColor: getStatusColor() }}></span>
            {assistantState}
          </div>

          {assistantState === 'PROACTIVE_SUGGESTION' && (
            <div className="proactive-suggestion-box">
              <div className="proactive-title">// PROACTIVE_SUGGESTION</div>
              <div className="proactive-text">{currentCommand}</div>
              <div className="proactive-buttons">
                <button className="proactive-btn accept" onClick={handleAccept}>
                  Accept
                </button>
                <button className="proactive-btn dismiss" onClick={handleDismiss}>
                  Dismiss
                </button>
              </div>
            </div>
          )}
          
          {chatHistory.length > 0 && (
            <div className="hud-chat-history">
              {chatHistory.map((msg, index) => (
                <div key={index} className={`hud-chat-message ${msg.sender}`}>
                  <span className="msg-sender">{msg.sender === 'user' ? 'YOU' : msg.sender === 'system' ? 'SYS' : 'BUDDY'}:</span>
                  <span className="msg-text">{msg.text}</span>
                </div>
              ))}
              <div ref={chatEndRef} />
            </div>
          )}
          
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
              <button className={assistantState === 'CONVERSATION_MODE_ACTIVE' ? 'active' : ''} onClick={() => { setAssistantState('CONVERSATION_MODE_ACTIVE'); setCurrentCommand('Conversation Active... Say anything!'); }}>CONV</button>
              <button className={assistantState === 'PROACTIVE_SUGGESTION' ? 'active' : ''} onClick={() => { setAssistantState('PROACTIVE_SUGGESTION'); setCurrentCommand("Reddy, you've been debugging wake-word detection for almost an hour. Would you like me to review the latest logs?"); }}>SUGG</button>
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

      {showMemory && (
        <div className="memory-panel glass">
          <div className="memory-panel-header">
            <h3>CORE_WORKING_MEMORY</h3>
            <button className="close-btn" onClick={() => setShowMemory(false)}>×</button>
          </div>

          <div className="memory-panel-grid">
            {/* Left Column: Projects and Tasks */}
            <div className="memory-column">
              <div className="section-title">
                <Folder size={16} />
                <span>PROJECT_TRACKER</span>
              </div>
              
              <div className="project-selector-container">
                <label>Active Project:</label>
                <select 
                  value={activeProject} 
                  onChange={(e) => handleChangeProject(e.target.value)}
                  className="project-select"
                >
                  <option value="global">global (General Context)</option>
                  {projects.map((p) => p.name !== 'global' && (
                    <option key={p.id} value={p.name}>{p.name}</option>
                  ))}
                  <option value="__new__">+ Create new project...</option>
                </select>
              </div>

              {/* Objective field */}
              <div className="project-objective-box">
                <strong>Current Objective:</strong>
                <div>{projects.find(p => p.name === activeProject)?.objective || 'No objective set.'}</div>
              </div>

              {/* Tasks Checklist */}
              <div className="tasks-container">
                <strong>Project Milestones:</strong>
                <form className="add-task-form" onSubmit={handleAddProjectTask}>
                  <input
                    type="text"
                    placeholder="Add task to checklist..."
                    value={newProjTaskText}
                    onChange={(e) => setNewProjTaskText(e.target.value)}
                  />
                  <button type="submit"><Plus size={14} /></button>
                </form>
                <div className="tasks-list">
                  {projectTasks.length === 0 ? (
                    <div className="empty-info">No tasks registered for this project.</div>
                  ) : (
                    projectTasks.map((t) => (
                      <div key={t.id} className={`task-item ${t.status}`}>
                        <button className="task-check" onClick={() => handleToggleTask(t.id)}>
                          {t.status === 'completed' ? <CheckSquare size={14} /> : <Square size={14} />}
                        </button>
                        <span className="task-text">{t.task_text}</span>
                        <button className="task-delete" onClick={() => handleDeleteTask(t.id)}>
                          <Trash2 size={12} />
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>

            {/* Right Column: Timeline & Memories */}
            <div className="memory-column overflow-y">
              <div className="section-title">
                <Brain size={16} />
                <span>WORKING_MEMORIES</span>
              </div>

              <form className="add-memory-form" onSubmit={handleAddMemory}>
                <input
                  type="text"
                  placeholder="Record fact or memory text..."
                  value={newMemoryText}
                  onChange={(e) => setNewMemoryText(e.target.value)}
                />
                <button type="submit">Record</button>
              </form>

              <div className="memories-list">
                {memories.length === 0 ? (
                  <div className="empty-info">No memories recorded yet.</div>
                ) : (
                  memories.map((m) => (
                    <div key={m.id} className={`memory-item-card ${m.is_pinned ? 'pinned' : ''}`}>
                      <div className="memory-item-header">
                        <span className="memory-proj">[{m.project_name}]</span>
                        <div className="memory-item-actions">
                          <button onClick={() => handleTogglePin(m.id, m.is_pinned)} title="Pin Memory">
                            <Pin size={12} className={m.is_pinned ? 'pinned-icon' : ''} />
                          </button>
                          <button onClick={() => handleStartEdit(m.id, m.content)} title="Edit Memory">
                            <Edit3 size={12} />
                          </button>
                          <button onClick={() => handleDeleteMemory(m.id)} title="Delete Memory">
                            <Trash2 size={12} />
                          </button>
                        </div>
                      </div>
                      
                      {editingMemoryId === m.id ? (
                        <div className="edit-memory-container">
                          <input 
                            type="text" 
                            value={editingText} 
                            onChange={(e) => setEditingText(e.target.value)} 
                          />
                          <button onClick={() => handleSaveEdit(m.id)}>Save</button>
                          <button onClick={() => setEditingMemoryId(null)}>Cancel</button>
                        </div>
                      ) : (
                        <div className="memory-item-content">{m.content}</div>
                      )}
                      
                      <div className="memory-item-meta">
                        <span>Rank: {(m.rank_score || 5.0).toFixed(1)}★</span>
                        <span>Uses: {m.frequency || 1}</span>
                      </div>
                    </div>
                  ))
                )}
              </div>

              {/* Historical Session Summaries */}
              <div className="section-title margin-top">
                <Terminal size={16} />
                <span>SESSION_SUMMARIES</span>
              </div>
              <div className="summaries-list">
                {sessionSummaries.length === 0 ? (
                  <div className="empty-info">No session summaries recorded yet.</div>
                ) : (
                  sessionSummaries.map((s) => (
                    <div key={s.id} className="summary-item-card">
                      <div className="summary-date">{s.timestamp}</div>
                      <div className="summary-text">{s.summary_text}</div>
                      <div className="summary-achieve">
                        <strong>Achievements:</strong>
                        <ul>
                          {s.achievements.map((a, idx) => (
                            <li key={idx}>{a}</li>
                          ))}
                        </ul>
                      </div>
                      <div className="summary-next">
                        <strong>Next Step:</strong> {s.next_suggested_task}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {showVision && (
        <div className="vision-panel glass">
          <div className="vision-panel-header">
            <div className="title-area">
              <Eye size={16} className="title-icon animate-pulse" />
              <h3>CORE_NEURAL_VISION_V1</h3>
            </div>
            <button className="close-btn" onClick={() => setShowVision(false)}>×</button>
          </div>

          <div className="vision-panel-content">
            {/* Capture controls */}
            <div className="vision-controls">
              <div className="control-group">
                <label>Active Provider:</label>
                <select 
                  value={visionProvider} 
                  onChange={(e) => sendWebSocketEvent('SET_VISION_PROVIDER', { provider: e.target.value })}
                  className="provider-select"
                >
                  <option value="gemini">Gemini Vision (Cloud)</option>
                  <option value="openai">OpenAI GPT-4o-mini (Cloud)</option>
                  <option value="local">Ollama LLaVA (Local)</option>
                </select>
              </div>

              <div className="capture-actions">
                <button 
                  className="capture-btn primary-btn"
                  onClick={() => sendWebSocketEvent('CAPTURE_SCREEN_MANUALLY', { question: "What is on my screen?", capture_type: "primary" })}
                  disabled={visionActive}
                >
                  <Camera size={14} />
                  <span>Capture Display</span>
                </button>
                <button 
                  className="capture-btn active-window-btn"
                  onClick={() => sendWebSocketEvent('CAPTURE_SCREEN_MANUALLY', { question: "What is on my screen?", capture_type: "active" })}
                  disabled={visionActive}
                >
                  <Eye size={14} />
                  <span>Capture Window</span>
                </button>
              </div>
            </div>

            {/* Loading / Status overlay */}
            {visionActive && (
              <div className="vision-loading-overlay">
                <div className="spinner"></div>
                <span>Perceiving and analyzing display frame...</span>
              </div>
            )}

            {/* Display screenshot */}
            {latestScreenshot ? (
              <div className="screenshot-display-container">
                <span className="lbl">// CAPTURED_FRAME</span>
                <div className="screenshot-frame">
                  <img src={latestScreenshot} alt="Latest Screenshot Capture" className="screenshot-img" />
                </div>
              </div>
            ) : (
              <div className="no-screenshot-card">
                <Camera size={28} className="placeholder-icon" />
                <span>No screen frame captured yet. Use the TALK button or click "Capture Display" above.</span>
              </div>
            )}

            {/* Display analysis */}
            {latestAnalysis && (
              <div className="vision-analysis-results">
                <div className="section-title margin-top">
                  <Terminal size={14} />
                  <span>ANALYSIS_REPORT</span>
                </div>

                <div className="meta-info-grid">
                  <div className="meta-item">
                    <span className="label">APP_FOREGROUND:</span>
                    <span className="value">{latestAnalysis.application || 'unknown'}</span>
                  </div>
                  <div className="meta-item">
                    <span className="label">SCREEN_TYPE:</span>
                    <span className="value tag">{latestAnalysis.screen_type || 'unknown'}</span>
                  </div>
                </div>

                {/* Visible Elements */}
                {latestAnalysis.visible_elements && latestAnalysis.visible_elements.length > 0 && (
                  <div className="result-section">
                    <strong>VISIBLE_ELEMENTS:</strong>
                    <div className="elements-badge-container">
                      {latestAnalysis.visible_elements.map((el, idx) => (
                        <span key={idx} className="element-badge">{el}</span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Important Text */}
                {latestAnalysis.important_text && latestAnalysis.important_text.length > 0 && (
                  <div className="result-section">
                    <strong>IMPORTANT_TEXT:</strong>
                    <ul className="text-items-list">
                      {latestAnalysis.important_text.map((txt, idx) => (
                        <li key={idx}>{txt}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Errors Display */}
                {latestAnalysis.errors && latestAnalysis.errors.length > 0 && (
                  <div className="result-section errors-card">
                    <strong className="error-title">ERRORS_DETECTED:</strong>
                    <ul className="error-items-list">
                      {latestAnalysis.errors.map((err, idx) => (
                        <li key={idx} className="error-item">{err}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Recommended Actions */}
                {latestAnalysis.recommended_actions && latestAnalysis.recommended_actions.length > 0 && (
                  <div className="result-section actions-card">
                    <strong>RECOMMENDED_ACTIONS:</strong>
                    <ul className="action-items-list">
                      {latestAnalysis.recommended_actions.map((act, idx) => (
                        <li key={idx} className="action-item">{act}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
