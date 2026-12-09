-- Countdown and input live in the same window as all media. No Tk/X11 overlay.
local mp = require 'mp'
local utils = require 'mp.utils'
local state = {rotation = 0, footer_left = '', footer_right = '', status = ''}
local overlay = mp.create_osd_overlay('ass-events')
local previous = ''
local board_visible, board_pending, board_started = nil, nil, nil
local seek_feedback = nil

local function escape(text)
    return tostring(text or ''):gsub('\\', '\\' .. '\239\187\191'):gsub('{', '\\{'):gsub('}', '\\}'):gsub('\n', '\\N')
end

local function render()
    local now = os.time()
    local deadline = tonumber(state.deadline)
    local left = deadline and math.max(0, math.ceil(deadline - now)) or nil
    local countdown = left and tostring(left) or ''
    if countdown ~= state.last_countdown then
        mp.commandv('script-message', 'eposter-state', 'countdown', countdown)
        state.last_countdown = countdown
    end
    local w, h = mp.get_osd_size()
    if not w or w <= 0 or h <= 0 then return end
    local rotation = tonumber(state.rotation) or 0
    local lw, lh = w, h
    if rotation == 90 or rotation == 270 then lw, lh = h, w end
    -- Keep in sync with overlay_scale/uncover_overlays in display_handler.py.
    local scale = math.max(0.75, math.min(w, h) / 1080)
    local lines = {}
    local fade = 0
    local function position(x, y)
        if rotation == 90 then return w-y, x end
        if rotation == 180 then return w-x, h-y end
        if rotation == 270 then return y, h-x end
        return x, y
    end
    local function tags(x, y, alignment)
        local px, py = position(x, y)
        return string.format('\\rDefault\\fscx100\\fscy100\\an%d\\pos(%.2f,%.2f)\\frz%d\\bord0\\shad0\\alpha&H%02X&', alignment or 7, px, py, -rotation, fade)
    end
    local function text(x, y, value, size, color, alignment, bold, font, white_outline)
        local stroke = white_outline and string.format('\\bord%.2f\\3c&HFFFFFF&', white_outline) or ''
        lines[#lines+1] = '{' .. tags(x,y,alignment) .. '\\fn' .. (font or 'DejaVu Sans') ..
                         '\\b' .. (bold and '1' or '0') .. '\\fs' .. size ..
                         '\\1c&H' .. color .. '&' .. stroke .. '}' .. escape(value)
    end
    local function box(x, y, width, height, color, alpha, radius)
        local r = radius or 0
        local path = string.format('m %d 0 l %d 0 b %d 0 %d 0 %d %d l %d %d b %d %d %d %d %d %d l %d %d b 0 %d 0 %d 0 %d l 0 %d b 0 0 0 0 %d 0',
            r,width-r,width,width,width,r,width,height-r,width,height,width,height,width-r,height,r,height,height,height,height-r,r,r)
        local opacity = string.format('%02X', math.max(fade, tonumber(alpha,16) or 0))
        lines[#lines+1] = '{' .. tags(x,y) .. '\\1c&H' .. color .. '&\\1a&H' .. opacity .. '&\\p1}' .. path .. '{\\p0}'
    end
    -- Light information board is an application-local overlay on a white still.
    -- Only the row region fades; the header, footer and clocks remain stationary.
    local function fit(value, width, size)
        local chars = {}
        for c in tostring(value or ''):gmatch('[%z\1-\127\194-\244][\128-\191]*') do chars[#chars+1] = c end
        local limit = math.max(1, math.floor(width / (size * .66)))
        if #chars > limit then
            return table.concat(chars, '', 1, math.max(1,limit-1)) .. '…'
        end
        return table.concat(chars)
    end
    local unit = math.min(w,h)
    local footer_height = math.floor((state.time_mode and .05535*unit or 48*scale) + .5)
    if state.information and board_visible then
        local page_fade = 0
        if board_started then
            local elapsed = mp.get_time() - board_started
            if elapsed >= .18 and board_pending then
                board_visible, board_pending = board_pending, nil
            end
            if elapsed < .36 then
                page_fade = math.floor(255 * (1 - math.abs(elapsed - .18) / .18))
            else
                board_started = nil
            end
        end

        local info = board_visible
        local g = info.geometry
        local u = g.unit
        local portrait = lh > lw
        local navy, gold, white = '723E00', '43B1DE', 'FFFFFF'
        local ink, muted, tint = '2D2925', '6B6156', 'F2F9FC'
        local gutter = lw * (portrait and .04 or .03)
        local available = lw
        local columns = portrait and {0, .15, .30, .74, 1} or {0, .12, .26, .76, 1}
        if info.with_qr then
            columns = portrait and {0, .11, .22, .67, .83, 1} or {0, .09, .18, .68, .86, 1}
        end
        local padding = portrait and u or .8*u
        local function cell(index) return available*columns[index] + padding end
        local function cell_width(index)
            return available * (columns[index+1] - columns[index]) - 2*padding
        end

        -- Navy Banner / Standard / None from the approved HTML review.
        box(0,0,lw,lh,white,'00')
        box(0,0,lw,g.banner,navy,'00')
        local clock_width = u * (portrait and 19 or 12)
        local clock_size = u * (portrait and 3.6 or 2.2)
        local title_size = u * (portrait and 4.6 or 2.7)
        local title_width = lw - 2*gutter - 2*clock_width - 2*u
        title_size = math.min(title_size, title_width / 10)
        local heading = info.with_qr and 'Presentation Schedule' or 'Today’s Screens'
        if info.with_qr then title_size = math.min(title_size,title_width/#heading/.66) end
        text(gutter,g.banner*.17,fit(heading,title_width,title_size),title_size,white,7,true)
        local subtitle = info.date
        if info.conference and info.conference ~= '' then subtitle = info.conference .. ' · ' .. subtitle end
        local subtitle_size = u*(portrait and 2 or 1.13)
        subtitle_size = math.min(subtitle_size, title_width/math.max(1,#subtitle)/.66)
        text(gutter,g.banner*.69,subtitle,subtitle_size,white,7)
        local function clock(x, label, timestamp)
            local parts = os.date('!*t', timestamp)
            local hour = parts.hour % 12
            local value = string.format('%d:%02d %s', hour == 0 and 12 or hour,
                                        parts.min, parts.hour < 12 and 'AM' or 'PM')
            local label_size = math.min(u*(portrait and 1.45 or .85), (clock_width-u)/#label/.66)
            text(x,g.banner*.24,label,label_size,gold,7,true)
            text(x,g.banner*.43,value,clock_size,white,7)
        end
        clock(lw-gutter-2*clock_width,info.timezone_label or 'Local',now+(info.utc_offset or 0))
        clock(lw-gutter-clock_width,'GMT',now)

        local rows = info.rows or {}
        if #rows == 0 then
            text(lw/2,lh/2-24*scale,'No presentations scheduled.',32*scale,navy,5,false)
            text(lw/2,lh/2+24*scale,'Sessions from all screens appear here.',18*scale,muted,5)
        else
            box(0,g.top,available,g.headings,gold,'00')
            local heading_size = u * (portrait and 1.37 or .85)
            local headings = info.with_qr and {'SCREEN','PAPER ID','PAPER TITLE','DATE / LOCAL TIME','BOOK SLOT'}
                             or {'SCREEN','PAPER ID','PAPER / AUTHOR','LOCAL TIME'}
            for i, label in ipairs(headings) do
                local size = math.min(heading_size,cell_width(i)/#label/.66)
                text(cell(i),g.top+g.headings/2,label,size,navy,4,true)
            end

            fade = page_fade
            local striped = false
            for i, row in ipairs(rows) do
                local y = g.top + g.headings + (i-1)*g.row_height
                local cy = y + g.row_height/2
                if row.screen_span > 0 then
                    striped = not striped
                    local group_height = g.row_height*row.screen_span
                    if striped then box(0,y,available,group_height,tint,'00') end
                    local center_x = available*columns[2]/2
                    local center_y = y + group_height/2
                    local badge_width = u * (portrait and 8.2 or 5.1)
                    local badge_height = u * (portrait and 6 or 3.5)
                    local number = row.screen
                    if number:match('^%d$') then number = '0' .. number end
                    local badge_size = u * (portrait and 3.6 or 2)
                    badge_size = math.min(badge_size, (badge_width-u) / math.max(1,#number) / .66)
                    box(center_x-badge_width/2,center_y-badge_height/2,badge_width,badge_height,gold,'00')
                    text(center_x,center_y,number,badge_size,navy,5,true)
                end

                local paper_size = u * (portrait and 2.4 or 1.2)
                text(cell(2),cy,fit(row.paper,cell_width(2),paper_size),paper_size,ink,4)
                local title_font = u * (portrait and 2.4 or 1.2)
                if info.with_qr then title_font = title_font * .8075 end
                local author_font = u * (portrait and 1.95 or 1)
                local title = fit(row.title,cell_width(3),title_font)
                local author = fit(row.author,cell_width(3),author_font)
                if info.with_qr then
                    -- Wrap the complete title, reducing size only when necessary.
                    local function wrap(value, size)
                        local wrapped, line = {}, ''
                        for word in tostring(value):gmatch('%S+') do
                            local candidate = line == '' and word or line .. ' ' .. word
                            if line ~= '' and fit(candidate,cell_width(3),size) ~= candidate then
                                wrapped[#wrapped+1] = line
                                line = word
                            else line = candidate end
                        end
                        if line ~= '' then wrapped[#wrapped+1] = line end
                        return wrapped
                    end
                    local wrapped = wrap(row.title,title_font)
                    local author_height = row.author ~= '' and author_font*1.5 or 0
                    local space = g.row_height-2*u-author_height
                    while #wrapped*title_font*1.3 > space and title_font > u*.8 do
                        title_font = title_font*.94
                        wrapped = wrap(row.title,title_font)
                    end
                    local line_height = title_font*1.3
                    local first_y = cy-(#wrapped-1)*line_height/2-author_height/2
                    for j, line in ipairs(wrapped) do
                        text(cell(3),first_y+(j-1)*line_height,line,title_font,ink,4,true)
                    end
                    if row.author ~= '' then
                        text(cell(3),first_y+#wrapped*line_height,author,author_font,muted,4)
                    end
                elseif portrait and title ~= row.title then
                    local prefix = title:gsub('…$', '')
                    local first = prefix:match('^(.*)%s+%S*$') or prefix
                    local rest = row.title:sub(#first+1):gsub('^%s+', '')
                    text(cell(3),cy-2.5*u,first,title_font,ink,4,true)
                    text(cell(3),cy,fit(rest,cell_width(3),title_font),title_font,ink,4,true)
                    text(cell(3),cy+2.6*u,author,author_font,muted,4)
                else
                    local gap = u * (portrait and 1.6 or .9)
                    text(cell(3),cy-gap,title,title_font,ink,4,true)
                    text(cell(3),cy+gap,author,author_font,muted,4)
                end

                if info.with_qr then
                    local time_size = u*(portrait and 1.9 or 1.15)
                    local date_size = math.min(u*(portrait and 1.65 or 1),cell_width(4)/12/.66)
                    local dates = row.date_lines or {row.session_date}
                    if #dates > 1 then date_size = math.min(date_size,cell_width(4)/14/.66) end
                    for j, date in ipairs(dates) do
                        text(cell(4),cy-2*u+(j-1)*date_size*1.2,date,date_size,muted,4)
                    end
                    text(cell(4),cy+u*.5,row.start_time,time_size,navy,4,true)
                    text(cell(4),cy+u*2.5,'– ' .. row.end_time,time_size,navy,4,true)
                    local qr = row.qr
                    if qr and qr ~= utils.null then
                        local module = math.floor(math.min(cell_width(5),g.row_height-2*u)/(qr.size+8))
                        if module >= 1 then
                            local side = (qr.size+8)*module
                            local x = math.floor(cell(5)+(cell_width(5)-side)/2+.5)
                            local yq = math.floor(cy-side/2+.5)
                            box(x,yq,side,side,white,'00')
                            local paths = {}
                            for _, run in ipairs(qr.runs) do
                                local left, top = (run[1]+4)*module, (run[2]+4)*module
                                local right, bottom = left+run[3]*module, top+module
                                paths[#paths+1] = string.format('m %d %d l %d %d %d %d %d %d',
                                    left,top,right,top,right,bottom,left,bottom)
                            end
                            lines[#lines+1] = '{' .. tags(x,yq) .. '\\1c&H000000&\\p1}' .. table.concat(paths,' ') .. '{\\p0}'
                        end
                    else
                        text(cell(5)+cell_width(5)/2,cy,'QR unavailable',u*(portrait and 1.4 or .8),muted,5)
                    end
                else
                local time_size = u * (portrait and 2 or 1.2)
                local time_chars = #(row.session:gsub('–','-'))
                time_size = math.min(time_size, cell_width(4)/math.max(1,time_chars)/.64)
                local date_gap = row.session_date ~= '' and u*(portrait and 1.4 or .8) or 0
                text(cell(4),cy-date_gap,row.session,time_size,navy,4,true)
                if date_gap > 0 then
                    local date_size = u*(portrait and 1.55 or .86)
                    text(cell(4),cy+date_gap,fit(row.session_date,cell_width(4),date_size),date_size,muted,4)
                end
                end
            end
            fade = 0
        end
        local meta_y = lh-footer_height-g.meta/2
        local meta_size = u*(portrait and 1.55 or .84)
        text(gutter,meta_y,fit(info.notice,available*.60,meta_size),meta_size,muted,4)
        text(lw-gutter,meta_y,info.label,meta_size,muted,6)
    end
    if state.time_mode then
        -- White Ledger from docs/time-mode-preview.html, scaled to the short edge.
        local mono = 'Liberation Mono'
        local y = lh-footer_height
        local cy = y+footer_height/2
        local padding = unit*.04
        local divider = math.max(1, math.floor(unit/1080+.5))
        local underline = 2*divider
        local label_size, id_label_size = unit*.019, unit*.024525
        local id_size, timer_size = unit*.032, unit*.0387
        local timer_label = 'Time left: '
        local value = deadline and string.format('%02d:%02d', math.floor(left/60), left%60)
                      or (state.screensaver and '--' or nil)
        local clock_text_width = (#timer_label*label_size+#(value or '')*timer_size)*.6
        local clock_width = math.floor(math.max(unit*.29, clock_text_width+unit*.03)+.5)
        local id_width = (lw-clock_width)/2-2*padding
        local address = state.access_url or state.footer_right or ''
        local paper = state.paper_id
        local screen = tostring(state.screen_number or '—')
        if screen:match('^%d$') then screen = '0' .. screen end

        box(0,y,lw,footer_height,'FFFFFF','00')
        box(0,y,lw,divider,'C4C4C4','00')
        text(lw-unit*.025,unit*.016,address,unit*.019,'666666',6,false,mono)

        local function inline(x, alignment, label, value, size, ink, prefix_size, prefix_ink)
            local prefix = string.format('\\fn%s\\b0\\fs%.3f\\1c&H%s&', mono, prefix_size, prefix_ink)
            local suffix = string.format('\\b1\\fs%.3f\\1c&H%s&', size, ink)
            lines[#lines+1] = '{' .. tags(x,cy,alignment) .. prefix .. '}' .. escape(label) ..
                             '{' .. suffix .. '}' .. escape(value)
        end
        local function id(x, alignment, label, identifier)
            local available = id_width-#label*id_label_size*.6
            local size = math.max(unit*.016, math.min(id_size, available/(math.max(1,#identifier)*.61)))
            local value = #identifier*size*.6 <= available and identifier or fit(identifier,available,size)
            inline(x,alignment,label,value,size,'202020',id_label_size,'595959')
        end
        id(padding,4,'Paper ID: ',paper and paper ~= '' and tostring(paper) or (state.screensaver and '--' or '—'))
        id(lw-padding,6,'Screen NO : ',screen)

        if value then
            local fill, ink = 'FFFFFF', '262626'
            if left and left < 60 then
                fill, ink = '9B99FF', '1D1965'
            elseif left and left < 150 then
                fill, ink = 'C2E2FF', '162D51'
            end
            local inset = math.max(divider, math.floor(unit*.001+.5))
            local height = footer_height-2*inset
            local tx = math.floor((lw-clock_width)/2)
            local ty = y+inset
            box(tx,ty,clock_width,height,fill,'00')
            box(tx,ty+height-underline,clock_width,underline,'929292','00')
            inline(lw/2,5,timer_label,value,timer_size,ink,label_size,ink)
        end
    else
        -- Thin, fixed footer: screen at left, paper in the center, access URL at right.
        local center_y = lh-footer_height/2
        box(0,lh-footer_height,lw,footer_height,'FAFAFA','00')
        if not state.information then
            box(0,lh-footer_height,lw,math.max(1,math.floor(scale)),'DAD8D4','00')
        end
        local padding = 32*scale
        local paper = state.information and 'Session directory' or ('Paper ID  ' .. (state.paper_id or ''))
        if not state.paper_id and state.footer_left then paper=state.footer_left end
        local address = state.access_url or state.footer_right or ''
        local screen = 'Screen no.  ' .. (state.screen_number or '—')
        local function footer_text(x,value,alignment,width,preferred)
            if state.information then
                local size = math.min(preferred*scale, width/math.max(1,#value)/.66)
                text(x,center_y,value,size,'3B3630',alignment,true)
                return
            end
            local size = math.min(preferred*scale, width/math.max(1,#tostring(value))/.62)
            size = math.max(12*scale,size)
            text(x,center_y,fit(value,width,size),size,'3B3630',alignment,true,'DejaVu Sans')
        end
        footer_text(padding,screen,4,lw*.29,state.information and 19 or 24)
        footer_text(lw/2,paper,5,lw*.34,state.information and 19 or 26)
        footer_text(lw-padding,address,6,lw*.29-padding,state.information and 15 or 20)
        -- Session timer stays live at the top right even while mpv is paused.
        if deadline then
            local value = string.format('%02d:%02d', math.floor(left/60), left%60)
            local tw, th = math.max(96, #value*19)*scale, 36*scale
            local tx, ty = lw-tw-8*scale, 8*scale
            box(tx,ty,tw,th,'D6D2CC','00',2*scale)
            box(tx+1,ty+1,tw-2,th-2,'FFFFFF','00',2*scale)
            text(tx+tw/2,ty+th/2,value,28*scale,'403930',5)
        end
    end
    -- Pause indicator above the footer; mute has no on-screen icon.
    if not state.information and not state.screensaver then
        local y = lh-footer_height-72*scale
        local function indicator(x)
            box(x,y,42*scale,42*scale,'DAD6D0','00',4*scale)
            box(x+1,y+1,42*scale-2,42*scale-2,'FFFFFF','00',4*scale)
        end
        if state.paused then
            local x = 28*scale
            indicator(x)
            box(x+14*scale,y+12*scale,5*scale,18*scale,'6A6359','00')
            box(x+23*scale,y+12*scale,5*scale,18*scale,'6A6359','00')
        end
    end
    if seek_feedback then
        local remaining = seek_feedback.expires - mp.get_time()
        if remaining <= 0 then
            seek_feedback = nil
        elseif not state.information and not state.screensaver then
            local forward = seek_feedback.offset > 0
            local x, y = lw*(forward and .75 or .25), (lh-footer_height)/2
            fade = math.floor(255 * math.max(0, 1-remaining/.25))
            box(x-42*scale,y-42*scale,84*scale,84*scale,'181818','60',42*scale)
            local arrows = forward and 'm 0 0 l 8 6 0 12 0 0 m 10 0 l 18 6 10 12 10 0'
                           or 'm 8 0 l 0 6 8 12 8 0 m 18 0 l 10 6 18 12 18 0'
            lines[#lines+1] = '{' .. tags(x,y-13*scale,5) ..
                string.format('\\fscx%.2f\\fscy%.2f\\1c&HFFFFFF&\\p1}',100*scale,100*scale) .. arrows .. '{\\p0}'
            text(x,y+12*scale,forward and '+5' or '-5',26*scale,'FFFFFF',5,true)
            fade = 0
        end
    end
    if not state.screensaver and state.status and state.status ~= '' then
        local size = math.max(18, math.floor(lw/45))
        local value = tostring(state.status)
        local x = math.max(24, (lw - #value*size*0.6)/2)
        box(0,lh/2-12,lw,size*2.2,'F5F5F5','00',0)
        text(x,lh/2,value,size,'3B3630')
    end
    if state.pointer and state.pointer.x and state.pointer.y then
        local x, y = tonumber(state.pointer.x), tonumber(state.pointer.y)
        if x and y then
            local dot_scale = 100*scale
            local dot = 'm 0 7 b 0 3 3 0 7 0 11 0 14 3 14 7 14 11 11 14 7 14 3 14 0 11 0 7'
            lines[#lines+1] = '{' .. tags(x,y,5) ..
                string.format('\\fscx%.2f\\fscy%.2f\\1c&H2727EE&\\3c&HFFFFFF&\\bord%.2f\\p1}',
                    dot_scale, dot_scale, math.max(1, scale)) .. dot .. '{\\p0}'
        end
    end
    local data = table.concat(lines, '\n')
    local key = data .. w .. ':' .. h
    if key == previous then return end
    previous = key
    overlay.res_x, overlay.res_y, overlay.data = w, h, data
    overlay:update()
end

mp.register_script_message('eposter-overlay', function(json)
    local parsed = utils.parse_json(json)
    if parsed then
        local info = parsed.information
        if info and info ~= utils.null then
            if board_pending and info.generation == board_pending.generation then
                board_pending = info
            elseif board_visible and info.generation == board_visible.generation then
                board_visible = info
            elseif board_visible and info.animate then
                board_pending = info
                if not board_started then board_started = mp.get_time() end
            else
                board_visible = info
                board_pending=nil; board_started=nil
            end
        else
            board_visible=nil; board_pending=nil; board_started=nil
            parsed.information=nil
        end
        if parsed.information or parsed.screensaver then seek_feedback = nil end
        state = parsed; previous = ''; render()
    end
end)
mp.observe_property('osd-dimensions', 'native', function() previous = ''; render() end)
local next_idle_render = 0
mp.add_periodic_timer(0.033, function()
    local now = mp.get_time()
    if board_started or seek_feedback or now >= next_idle_render then
        render()
        next_idle_render = now + .25
    end
end)

-- Keep every accepted step while mpv decodes a seek. Only one seek is in flight,
-- so a restart for an earlier target cannot discard later button presses.
local seek_target, seek_issued = nil, nil
local function clear_seek()
    seek_target, seek_issued = nil, nil
end
local function apply_seek()
    seek_issued = seek_target
    if not mp.commandv('seek', seek_issued, 'absolute+exact') then clear_seek() end
end
local function clear_file_seek()
    clear_seek()
    seek_feedback = nil
    render()
end
mp.register_event('start-file', clear_file_seek)
mp.register_event('end-file', clear_file_seek)
mp.register_event('playback-restart', function()
    if seek_target == nil then return end
    if seek_target ~= seek_issued then
        apply_seek()
    else
        clear_seek()
    end
end)
mp.register_script_message('eposter-seek', function(path, offset)
    offset = tonumber(offset)
    if (offset ~= 5 and offset ~= -5) or mp.get_property('path') ~= path
        or not mp.get_property_bool('seekable', false) then return end
    local duration = mp.get_property_number('duration')
    local position = seek_target or mp.get_property_number('time-pos')
    if not duration or duration <= 0 or duration == math.huge or duration ~= duration
        or not position or position ~= position or math.abs(position) == math.huge then return end
    seek_target = ((position + offset) % duration + duration) % duration
    if seek_issued == nil then apply_seek() end
    if seek_target ~= nil then
        seek_feedback = {offset = offset, expires = mp.get_time()+1}
        render()
    end
end)

local function send(key, x, y)
    mp.commandv('script-message', 'eposter-input', key, tostring(x or 0), tostring(y or 0))
end
for _, key in ipairs({'q','ESC','ENTER','SPACE','UP','DOWN','PGUP','PGDWN','WHEEL_UP','WHEEL_DOWN'}) do
    mp.add_forced_key_binding(key, 'eposter-' .. key, function() send(key) end, {repeatable=key ~= 'SPACE'})
end
for _, key in ipairs({'m', 'M'}) do
    mp.add_forced_key_binding(key, 'eposter-menu-' .. key, function() send('M') end)
end

-- Opt-in laptop test. Read only pointer motion inside the mpv window and
-- sample at the receiver's approximate motion rate.
if os.getenv('EPOSTER_TOUCHPAD_AIM') == '1' then
    local last = nil
    local function sample()
        local position = mp.get_property_native('mouse-pos')
        if not position or not position.hover then
            last = nil
            return
        end
        if last and (position.x ~= last.x or position.y ~= last.y) then
            send('TOUCHPAD_AIM', position.x-last.x, position.y-last.y)
        end
        last = position
    end
    local aim_timer = mp.add_periodic_timer(.02, sample)
    aim_timer:kill()
    local function stop_aim()
        aim_timer:kill()
        last = nil
    end
    mp.add_forced_key_binding('a', 'eposter-touchpad-aim', function(event)
        if event.event == 'up' or event.canceled then
            stop_aim()
        elseif event.event == 'down' then
            last = nil
            send('TOUCHPAD_AIM_START')
            sample()
            aim_timer:resume()
        end
    end, {complex=true})
    mp.observe_property('focused', 'bool', function(_, focused)
        if focused == false then stop_aim() end
    end)
end

local press = nil
mp.add_forced_key_binding('MBTN_LEFT', 'eposter-click', function(event)
    local x, y = mp.get_mouse_pos()
    if event.event == 'down' then
        press = {x=x, y=y}
    elseif event.event == 'up' then
        if press and math.abs(y-press.y) + math.abs(x-press.x) > 15 then
            send('DRAG', x-press.x, y-press.y)
        else
            send('CLICK', x, y)
        end
        press = nil
    elseif event.event == 'press' then
        send('CLICK', x, y)
    end
end, {complex=true})
-- Prevent default double click fullscreen toggles and right click actions.
mp.add_forced_key_binding('MBTN_LEFT_DBL', 'eposter-double', function() end)
mp.add_forced_key_binding('MBTN_RIGHT', 'eposter-right', function() send('ESC') end)

mp.register_script_message('eposter-ping', function()
    mp.commandv('script-message', 'eposter-state', 'ready', '1')
end)
