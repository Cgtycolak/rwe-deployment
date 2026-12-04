import { fetchPastDayCached, istanbulDate } from '../utils/helpers.js';
import { drawHeatmap } from '../utils/heatmap-view.js';

export const heatmap = {
    // Helper functions
    toggleLoading: null,
    displayMessage: null,
    toggleButtonLoading: null,

    // Initialize with helper functions
    setup(helpers) {
        if (!helpers) {
            console.error('No helpers provided to Heatmap module');
            return;
        }
        this.toggleLoading = helpers.toggleLoading;
        this.displayMessage = helpers.displayMessage;
        this.toggleButtonLoading = helpers.toggleButtonLoading;
    },

    async loadHeatmapData(date = null) {
        const button = document.getElementById('load_heatmap');
        const toggleButton = document.getElementById('toggle_realtime');
        const spinner = button.querySelector('.spinner-border');
        const buttonText = button.querySelector('.button-content');
        const heatmapContainer = document.getElementById('heatmap_container');
        
        try {
            // Show loading state
            button.disabled = true;
            spinner.classList.remove('d-none');
            buttonText.textContent = 'Loading...';
            
            const selectedDate = date || istanbulDate();
            
            // Check if selected date is today
            const today = istanbulDate();
            const isToday = selectedDate === today;

            // Reset toggle button and realtime state
            toggleButton.textContent = 'Show Realtime';
            this.realtimeVisible = false;
            this.selectedDate = selectedDate;  // Store date for later use
            
            // Hide realtime sections and comparison
            const realtimeSection = document.getElementById('generation_heatmap_realtime').parentElement;
            const realtimeDiffSection = document.getElementById('generation_heatmap_realtime_difference').parentElement;
            const comparisonContainer = document.getElementById('comparison_container');
            realtimeSection.style.display = 'none';
            realtimeDiffSection.style.display = 'none';
            comparisonContainer.style.display = 'none';

            // Fetch KGUP versions only
            const [firstVersionResponse, currentVersionResponse] = await Promise.all([
                fetchPastDayCached("/heatmap_data", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ 
                        date: selectedDate,
                        version: 'first'
                    })
                }),
                fetchPastDayCached("/heatmap_data", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ 
                        date: selectedDate,
                        version: 'current'
                    })
                })
            ]);

            const firstVersionResult = await firstVersionResponse.json();
            const currentVersionResult = await currentVersionResponse.json();

            if (firstVersionResult.code === 200 && currentVersionResult.code === 200) {
                heatmapContainer.style.display = 'block';
                
                // Store current version for difference calculation later
                this.currentVersionData = currentVersionResult.data;
                // Store first version for date comparison
                this.firstVersionData = firstVersionResult.data;
                
                // Display KGUP versions
                this.processAndDisplayHeatmap(firstVersionResult.data, selectedDate, 'first');
                this.processAndDisplayHeatmap(currentVersionResult.data, selectedDate, 'current');
                
                // Calculate and display KGUP differences (Final - First)
                const kgupDifferenceData = {
                    hours: firstVersionResult.data.hours,
                    plants: firstVersionResult.data.plants,
                    values: firstVersionResult.data.values.map((row, i) => 
                        row.map((val, j) => 
                            currentVersionResult.data.values[i][j] - val
                        )
                    )
                };
                this.processAndDisplayHeatmap(kgupDifferenceData, selectedDate, 'difference');

                // Enable toggle button only if not today
                toggleButton.disabled = isToday;
            }

        } catch (error) {
            console.error('Error loading heatmap data:', error);
            this.displayMessage("Error loading heatmap data", "danger");
            heatmapContainer.style.display = 'none';
            toggleButton.disabled = true;
        } finally {
            button.disabled = false;
            spinner.classList.add('d-none');
            buttonText.textContent = 'Load Heatmap';
        }
    },

    async loadDateComparison() {
        const button = document.getElementById('load_comparison');
        const spinner = button.querySelector('.spinner-border');
        const buttonText = button.querySelector('.button-content');
        const comparisonContainer = document.getElementById('comparison_container');
        const comparisonDate = document.getElementById('comparison_date').value;
        
        if (!comparisonDate) {
            this.displayMessage("Please select a comparison date", "warning");
            return;
        }
        
        if (!this.selectedDate) {
            this.displayMessage("Please load the main heatmap first", "warning");
            return;
        }
        
        if (comparisonDate === this.selectedDate) {
            this.displayMessage("Comparison date must be different from the main date", "warning");
            return;
        }
        
        try {
            // Show loading state
            button.disabled = true;
            spinner.classList.remove('d-none');
            buttonText.textContent = 'Loading...';
            
            // Fetch first version data for comparison date
            const comparisonResponse = await fetchPastDayCached("/heatmap_data", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ 
                    date: comparisonDate,
                    version: 'first'
                })
            });
            
            const comparisonResult = await comparisonResponse.json();
            
            if (comparisonResult.code === 200) {
                // Calculate difference (Selected Date - Comparison Date)
                const dateComparisonData = {
                    hours: this.firstVersionData.hours,
                    plants: this.firstVersionData.plants,
                    values: this.firstVersionData.values.map((row, i) => 
                        row.map((val, j) => 
                            val - comparisonResult.data.values[i][j]
                        )
                    )
                };
                
                // Show comparison container and display heatmap
                comparisonContainer.style.display = 'block';
                this.processAndDisplayHeatmap(
                    dateComparisonData, 
                    `${this.selectedDate} vs ${comparisonDate}`, 
                    'date_comparison'
                );
                
            } else {
                this.displayMessage("Failed to load comparison data", "danger");
            }
            
        } catch (error) {
            console.error('Error loading comparison data:', error);
            this.displayMessage("Error loading comparison data", "danger");
        } finally {
            button.disabled = false;
            spinner.classList.add('d-none');
            buttonText.textContent = 'Compare Dates';
        }
    },

    processAndDisplayHeatmap(data, date, version) {
        try {
            if (!data.values || !data.hours || !data.plants) {
                console.error("Data is missing required fields");
                this.displayMessage("Error: Missing required data fields", "danger");
                return;
            }

            let processedData = {
                values: data.values,
                hours: data.hours,
                plants: data.plants
            };

            if (version === 'date_comparison') {
                const netCol = processedData.values.map(row => row.reduce((sum, v) => sum + v, 0));
                processedData = {
                    values: processedData.values.map((row, i) => [...row, netCol[i]]),
                    hours: processedData.hours,
                    plants: [...processedData.plants, 'NET']
                };
            }

            this.displayHeatmap(processedData, date, version);
        } catch (error) {
            console.error('Error processing data:', error);
            this.displayMessage("Error processing data", "danger");
        }
    },

    displayHeatmap(data, date, version) {
        const elementId = version === 'first' ? 'generation_heatmap_first_version' : 
                         version === 'current' ? 'generation_heatmap_current' :
                         version === 'realtime' ? 'generation_heatmap_realtime' :
                         version === 'realtime_difference' ? 'generation_heatmap_realtime_difference' :
                         version === 'date_comparison' ? 'generation_heatmap_date_comparison' :
                         'generation_heatmap_difference';
        const element = document.getElementById(elementId);

        // Extract values from data
        const values = data.values;
        const hours = data.hours;
        const plants = data.plants;

        // Find min and max for color scaling
        const allValues = values.flat();
        const maxValue = Math.max(...allValues);
        const minValue = Math.min(...allValues);

        // For date_comparison the NET column (last col) totals are far larger than
        // individual plant differences — exclude it from the colorscale so plant
        // cells get proper color depth instead of appearing near-white.
        const scaleValues = (version === 'date_comparison')
            ? values.flatMap(row => row.slice(0, row.length - 1))
            : allValues;
        const scaleAbsMax = Math.max(
            Math.abs(Math.max(...scaleValues)),
            Math.abs(Math.min(...scaleValues))
        ) || 1;

        // Function to determine text color based on background value
        const getTextColor = (value) => {
            if (version === 'difference' || version === 'realtime_difference' || version === 'date_comparison') {
                // Diverging scale (blue→white→red): use absolute distance from 0.
                const normalizedAbs = Math.abs(value) / scaleAbsMax;
                return normalizedAbs > 0.6 ? 'white' : 'black';
            }
            const threshold = 0.3;
            const normalizedValue = (value - minValue) / (maxValue - minValue);
            return normalizedValue > threshold ? 'black' : 'white';
        };

        // Different color scale for difference heatmaps
        const colorscale = (version === 'difference' || version === 'realtime_difference' || version === 'date_comparison') ? [
            [0, 'blue'],      // Negative values
            [0.5, 'white'],   // Zero
            [1, 'red']        // Positive values
        ] : 'RdBu';

        const title = version === 'difference' ? 
            `Hourly Generation Difference MWh - ${date} (Final - First)` :
            version === 'realtime_difference' ?
            `Hourly Generation Difference MWh - ${date} (Realtime - Final)` :
            version === 'date_comparison' ?
            `Hourly Generation Difference MWh - ${date} (First Version)` :
            `Hourly Generation MWh - ${date} (${version === 'first' ? 'First Version' : version === 'current' ? 'Final Version' : 'Realtime'})`;

        const netIdx = plants.length - 1;
        const netShapes = (version === 'date_comparison') ? values.map((row, i) => ({
            type: 'rect',
            xref: 'x',
            yref: 'y',
            x0: netIdx - 0.5,
            x1: netIdx + 0.5,
            y0: i - 0.5,
            y1: i + 0.5,
            fillcolor: row[netIdx] >= 0 ? '#4caf50' : '#f44336',
            opacity: 1,
            layer: 'above',
            line: { width: 0 }
        })) : [];

        const layout = {
            title: {
                text: title,
                font: { size: 18 }
            },
            xaxis: {
                title: '',
                tickangle: -90,
                ticktext: plants,
                tickvals: Array.from({ length: plants.length }, (_, i) => i),
                tickfont: { size: 14 },
                tickmode: 'array',
                side: 'bottom'
            },
            yaxis: {
                title: 'Hour',
                ticktext: hours,
                tickvals: Array.from({ length: 24 }, (_, i) => i),
                autorange: 'reversed',
                tickfont: { size: 14 }
            },
            margin: { l: 80, r: 50, b: 300, t: 50, pad: 4 },
            width: 1400,
            height: 1000,
            plot_bgcolor: 'white',
            paper_bgcolor: 'white',
            shapes: netShapes,
            annotations: values.map((row, i) =>
                row.map((val, j) => ({
                    text: Math.round(val).toString(),
                    x: j,
                    y: i,
                    xref: 'x',
                    yref: 'y',
                    showarrow: false,
                    font: {
                        size: 14,
                        color: (version === 'date_comparison' && j === netIdx) ? 'white' : getTextColor(val)
                    }
                }))
            ).flat()
        };

        const heatmapTrace = {
            z: values,
            x: plants,
            y: hours,
            type: 'heatmap',
            colorscale: colorscale,
            showscale: true,
            colorbar: {
                title: 'MWh',
                titleside: 'right',
                thickness: 30,
                len: 1.029
            },
            // For difference heatmap, center the color scale at zero
            zmid: (version === 'difference' || version === 'realtime_difference' || version === 'date_comparison') ? 0 : undefined,
            // For date_comparison, clamp the scale to non-NET values so plant cells aren't washed out
            zmin: (version === 'date_comparison') ? -scaleAbsMax : undefined,
            zmax: (version === 'date_comparison') ? scaleAbsMax : undefined,
            hoverongaps: false,
            xgap: 1,
            ygap: 1
        };

        // Add hover template to show the difference values
        if (version === 'difference' || version === 'realtime_difference' || version === 'date_comparison') {
            heatmapTrace.hovertemplate = 
                'Hour: %{y}<br>' +
                'Plant: %{x}<br>' +
                'Difference: %{z:+.0f} MWh<extra></extra>';
        }

        drawHeatmap(element, heatmapTrace, layout, {
            responsive: true,
            displayModeBar: true,
            displaylogo: false,
            modeBarButtonsToRemove: ['lasso2d', 'select2d']
        });
    },

    async toggleRealtime() {
        const realtimeSection = document.getElementById('generation_heatmap_realtime').parentElement;
        const realtimeDiffSection = document.getElementById('generation_heatmap_realtime_difference').parentElement;
        const toggleButton = document.getElementById('toggle_realtime');

        if (this.realtimeVisible) {
            // Just hide the sections if they're already visible
            realtimeSection.style.display = 'none';
            realtimeDiffSection.style.display = 'none';
            toggleButton.textContent = 'Show Realtime';
            this.realtimeVisible = false;
            return;
        }

        try {
            // Show loading state
            toggleButton.disabled = true;
            toggleButton.textContent = 'Loading...';

            // Fetch realtime data
            const realtimeResponse = await fetchPastDayCached("/realtime_heatmap_data", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ date: this.selectedDate })
            });
            const realtimeResult = await realtimeResponse.json();

            if (realtimeResult.code === 200) {
                // Show the sections
                realtimeSection.style.display = 'block';
                realtimeDiffSection.style.display = 'block';
                
                // Display realtime data
                this.processAndDisplayHeatmap(realtimeResult.data, this.selectedDate, 'realtime');
                
                // Calculate and display differences
                const realtimeDifferenceData = {
                    hours: realtimeResult.data.hours,
                    plants: realtimeResult.data.plants,
                    values: realtimeResult.data.values.map((row, i) => 
                        row.map((val, j) => 
                            val - this.currentVersionData.values[i][j]
                        )
                    )
                };
                this.processAndDisplayHeatmap(realtimeDifferenceData, this.selectedDate, 'realtime_difference');
                
                toggleButton.textContent = 'Hide Realtime';
                this.realtimeVisible = true;
            } else {
                this.displayMessage("Failed to load realtime data", "danger");
            }
        } catch (error) {
            console.error('Error loading realtime data:', error);
            this.displayMessage("Error loading realtime data", "danger");
        } finally {
            toggleButton.disabled = false;
        }
    },

    init() {
        // Set default date to today
        const dateInput = document.getElementById('heatmap_date');
        if (dateInput) {
            dateInput.value = istanbulDate();
        }

        // Add event listeners
        document.getElementById('load_heatmap').addEventListener('click', () => {
            const date = document.getElementById('heatmap_date').value;
            this.loadHeatmapData(date);
        });

        document.getElementById('toggle_realtime').addEventListener('click', () => {
            this.toggleRealtime();
        });

        // NEW: Add event listener for date comparison
        document.getElementById('load_comparison').addEventListener('click', () => {
            this.loadDateComparison();
        });

        // Initialize state
        this.realtimeVisible = false;
        this.realtimeData = null;
        this.realtimeDifferenceData = null;
        this.firstVersionData = null;  // Store first version data for comparison
    }
};